"""Rules, difficulty levels, best times, view safety, hints and copy for 9x9 minesweeper."""

import copy
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game, Turn
from astrbot_plugin_play_together.state import PlayState, Room
from astrbot_plugin_play_together.minesweeper import (
    CELL_COUNT,
    COLS,
    DEFAULT_DIFFICULTY,
    DIFFICULTIES,
    DIFFICULTY_ORDER,
    MAX_BEST_TIME,
    MIN_BEST_TIME,
    MINES,
    NEIGHBORS,
    ROWS,
    SAFE_TOTAL,
    SAFE_ZONES,
    MinesweeperGame,
    difficulty_name,
    mines_for,
    parse_move,
    parse_level,
    position,
    safe_total_for,
)

BASE_PUBLIC_KEYS = {
    "rows", "cols", "mines", "safe_total", "flags_left", "flags_used",
    "revealed_count", "moves", "elapsed", "started", "started_at", "hint",
    "status", "ended", "finished", "outcome", "exploded", "grid", "last_event",
    "difficulty", "difficulty_name", "difficulties", "best_time", "best_times", "new_best",
}
GRID_KEYS = {"index", "row", "col", "revealed", "flag", "count", "mine"}
EVENT_KEYS = {"seq", "type", "index", "indices", "cause", "flagged", "first", "from", "new_best"}
DIFFICULTY_PUBLIC_KEYS = {"id", "name", "mines", "safe_total", "best_time"}
STATE_KEYS = {
    "rows", "cols", "difficulty", "mines", "mine_cells", "revealed", "flagged",
    "placed", "status", "started_at", "ended_at", "hint", "hint_count", "moves",
    "exploded", "best_times", "new_best", "paused_at", "event_seq", "last_event",
}

NO_BEST = {"easy": None, "standard": None, "expert": None}
LEVEL_NAMES = {"easy": "轻松", "standard": "标准", "expert": "挑战"}
LEVEL_MINES = {"easy": 8, "standard": 10, "expert": 13}

# Deterministic ten-mine layouts used by scenario tests.  MINE_WALL leaves
# cell 10 = (row 1, col 1) as a revealed "2" whose mines are 1 and 9, with
# cell 0 = (row 0, col 0) still covered; first click 80 is far from them.
MINE_WALL = (1, 9, 30, 31, 32, 40, 41, 52, 53, 63)
# MINE_TOP lets a first click at 40 cascade through every safe cell.
MINE_TOP = (0, 1, 2, 3, 4, 5, 6, 7, 8, 80)
# Same wall with fewer/more mines for the easy and expert scenarios.  Cell 0
# stays a covered safe "2" and never touches a zero, so it can be saved for a
# deliberate last move; first click 80 is outside every mine's neighbourhood.
MINE_WALL_EASY = (1, 9, 30, 31, 32, 40, 41, 63)
MINE_WALL_EXPERT = (1, 9, 20, 30, 31, 32, 40, 41, 52, 53, 54, 63, 64)
LEVEL_WALLS = {
    "easy": MINE_WALL_EASY,
    "standard": MINE_WALL,
    "expert": MINE_WALL_EXPERT,
}


def payload(action, index):
    return json.dumps({"action": action, "index": index}, ensure_ascii=False)


def level_payload(value):
    return json.dumps({"action": "level", "value": value}, ensure_ascii=False)


BAD_PAYLOADS = (
    "", "   ", "abc", "null", "true", "false", "0", "40", "[]", "[1, 2]", "{}",
    '{"action": "reveal"}', '{"index": 40}', '{"action": "reveal", "index": 40} trailing',
    '{"action": "reveal", "index": 40,}', '{"action": "reveal", "index": 40',
    '{"action": "reveal", "index": 40}\n{"action": "flag", "index": 0}',
    '{"action": "reveal", "index": -1}', '{"action": "reveal", "index": 81}',
    '{"action": "reveal", "index": 40.0}', '{"action": "reveal", "index": "40"}',
    '{"action": "reveal", "index": true}', '{"action": "reveal", "index": false}',
    '{"action": "reveal", "index": null}', '{"action": "open", "index": 40}',
    '{"action": "REVEAL", "index": 40}', '{"action": "reveal", "index": 40, "extra": 1}',
    '{"action": "reveal", "type": "reveal", "index": 40}',
    '{"action": ["reveal"], "index": 40}', '{"action": "reveal", "index": [40]}',
    '{"action": "reveal", "index": 1e2}', '{"action": "reveal", "index": 040}',
    '{"action": "reveal", "index": NaN}',
    '{"action": "reveal", "index": 999999999999999999999999}',
    '{"action": "reveal", "index": 40, "op": "flag"}',
    '{"action": "reveal", "index": ' + "[" * 100 + "]" * 100 + "}",
    "[" * 1500 + "]" * 1500,
    '{"action": "reveal", "index": 40}' + " " * 400 + "x",
    None, True, False, 40, 40.0, 3.5, [], [40], (), (40,), {}, b'{"action": "reveal", "index": 40}',
    object(),
    {"action": "reveal"}, {"index": 40}, {"action": "open", "index": 40},
    {"action": "reveal", "index": 40, "extra": 1},
    {"action": "reveal", "type": "flag", "index": 40},
    {"action": "reveal", "op": "reveal", "index": 40},
    {"action": "reveal", "index": True}, {"action": "reveal", "index": False},
    {"action": "reveal", "index": 40.0}, {"action": "reveal", "index": "40"},
    {"action": "reveal", "index": -1}, {"action": "reveal", "index": 81},
    {"action": "reveal", "index": [40]}, {"action": "reveal", "index": {"value": 40}},
    {"action": None, "index": 40}, {"action": ["reveal"], "index": 40},
    {"reveal": 40}, {"flip": 40}, {"action": "reveal", "index": 40, "_": None},
    # Invalid difficulty/level payloads are rejected just as silently.
    '{"action": "level"}', '{"action": "level", "value": "nightmare"}',
    '{"action": "level", "value": "Easy"}', '{"action": "level", "value": "标准"}',
    '{"action": "level", "value": 1}', '{"action": "level", "value": true}',
    '{"action": "level", "value": "easy", "index": 40}',
    '{"action": "level", "value": "easy", "extra": 1}',
    '{"action": "level", "value": "easy", "type": "level"}',
    '{"action": "level", "index": 40}', '{"action": "open", "value": "easy"}',
    '{"value": "easy"}', '{"action": "LEVEL", "value": "easy"}',
    {"action": "level"}, {"action": "level", "value": "nightmare"},
    {"action": "level", "value": "Easy"}, {"action": "level", "value": 1},
    {"action": "level", "value": True}, {"action": "level", "value": None},
    {"action": "level", "value": ["easy"]}, {"action": "level", "value": {"id": "easy"}},
    {"action": "level", "value": "easy", "index": 0},
    {"action": "level", "value": "easy", "extra": 1},
    {"action": "level", "value": "easy", "type": "level"},
    {"action": "level", "value": "easy", "op": "level"},
    {"action": "open", "value": "easy"}, {"action": "level", "index": 40},
    {"value": "easy"}, ["easy"], ("easy",),
)

BAD_LEVEL_PAYLOADS = (
    "", "   ", "abc", "null", "true", "false", "0", "40", "[]", "[1, 2]", "{}",
    '{"action": "level"}', '{"action": "level", "value": "nightmare"}',
    '{"action": "level", "value": "Easy"}', '{"action": "level", "value": "标准"}',
    '{"action": "level", "value": 1}', '{"action": "level", "value": true}',
    '{"action": "level", "value": "easy", "index": 40}',
    '{"action": "level", "value": "easy", "extra": 1}',
    '{"action": "level", "value": "easy", "type": "level"}',
    '{"action": "level", "value": "easy", "op": "level"}',
    '{"action": "open", "value": "easy"}', '{"action": "LEVEL", "value": "easy"}',
    '{"type": "level", "index": 40}', '{"value": "easy"}',
    '{"action": "level", "value": "easy"} trailing',
    '{"action": "level", "value": "easy"',
    '{"action": "level", "value": "easy"}\n{"action": "level", "value": "expert"}',
    '{"action": "level", "value": "easy"}' + " " * 400 + "x",
    None, True, False, 40, 40.0, [], [40], (), (40,), {}, b'{"action": "level", "value": "easy"}',
    object(),
    {"action": "level"}, {"value": "easy"}, {"action": "open", "value": "easy"},
    {"action": "level", "value": "nightmare"}, {"action": "level", "value": "Easy"},
    {"action": "level", "value": 1}, {"action": "level", "value": True},
    {"action": "level", "value": None}, {"action": "level", "value": ["easy"]},
    {"action": "level", "value": {"id": "easy"}},
    {"action": "level", "value": "easy", "index": 0},
    {"action": "level", "value": "easy", "extra": 1},
    {"action": "level", "value": "easy", "type": "level"},
    {"action": "level", "value": "easy", "op": "level"},
    {"action": None, "value": "easy"}, {"action": ["level"], "value": "easy"},
    {"action": "level", "index": 40}, {"level": "easy"},
)


class FakeClock:
    def __init__(self, now=100.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds
        return self.now


class ProbeRng:
    """Deterministic rng wrapper that counts sample() calls and can pin mines."""

    def __init__(self, seed=2025, fixed=None):
        self._rng = random.Random(seed)
        self.fixed = None if fixed is None else list(fixed)
        self.calls = 0

    def sample(self, population, k):
        self.calls += 1
        population = list(population)
        if self.fixed is not None:
            if len(self.fixed) != k or any(value not in population for value in self.fixed):
                raise AssertionError("fixed mine layout is not selectable from the candidate pool")
            return list(self.fixed)
        return self._rng.sample(population, k)


class ExplodingRng:
    """Any use of this rng fails the test."""

    def __init__(self):
        self.calls = 0

    def sample(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("rng must not be consumed here")


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.game = MinesweeperGame()

    def test_class_contract(self):
        self.assertIsInstance(self.game, Game)
        self.assertIs(self.game.category, PUZZLE_GAMES)
        self.assertEqual(self.game.name, "扫雷")
        for alias in ("扫雷", "minesweeper", "雷区"):
            self.assertIn(alias, self.game.aliases)
        self.assertEqual(self.game.web_script, "games/minesweeper.js")
        self.assertEqual(len(self.game.icon), 1)
        self.assertFalse(self.game.icon.isspace())
        self.assertIn("9×9", self.game.description)
        self.assertIn("10", self.game.description)
        self.assertTrue(self.game.duration)
        self.assertTrue(self.game.player_roles.get("human"))
        self.assertTrue(self.game.player_roles.get("ai"))

    def test_controls_are_custom_with_required_labels(self):
        self.assertEqual(
            self.game.controls({}),
            {"type": "custom", "again_label": "再来一局", "concede_label": "结束本局"},
        )

    def test_quick_messages_are_usable_pairs(self):
        messages = self.game.quick_messages
        self.assertGreaterEqual(len(messages), 3)
        for pair in messages:
            self.assertEqual(len(pair), 2)
            label, text = pair
            self.assertIsInstance(label, str)
            self.assertIsInstance(text, str)
            self.assertTrue(label.strip())
            self.assertTrue(text.strip())
            self.assertLessEqual(len(label), 16)

    def test_opening_is_generated_and_teaches_the_game(self):
        turn = self.game.opening(self.game.start({}, ExplodingRng()))
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        for keyword in ("9×9", "10 颗雷", "首击", "71", "插旗模式", "和值展开"):
            self.assertIn(keyword, turn.facts)

    def test_instructions_cover_rules_protocol_and_outcomes(self):
        text = self.game.instructions({})
        for keyword in (
            "9×9", "10 颗雷", "71", "首击", "3×3", "级联", "和值展开", "随机",
            "puzzle_win", "puzzle_over", "stopped", "all_mines", "hint",
            "reveal", "flag", "chord", "提示", "幂等",
        ):
            self.assertIn(keyword, text)


class ParseMoveTests(unittest.TestCase):
    def test_accepts_whitelisted_shapes(self):
        self.assertEqual(parse_move('{"action":"reveal","index":0}'), ("reveal", 0))
        self.assertEqual(parse_move('  {"type": "flag", "index": 80}  '), ("flag", 80))
        self.assertEqual(parse_move({"op": "chord", "index": 40}), ("chord", 40))
        self.assertEqual(parse_move({"action": "flag", "index": 80}), ("flag", 80))
        self.assertEqual(parse_move({"type": "reveal", "index": 40}), ("reveal", 40))
        self.assertEqual(parse_move({"op": "flag", "index": 0}), ("flag", 0))
        self.assertEqual(parse_move('{"action": "chord", "index": 40}'), ("chord", 40))

    def test_rejects_everything_else(self):
        for value in BAD_PAYLOADS:
            with self.subTest(value=repr(value)):
                self.assertIsNone(parse_move(value))

    def test_parse_move_never_accepts_level_payloads(self):
        for value in ("easy", "standard", "expert"):
            for raw in (level_payload(value), {"action": "level", "value": value},
                        {"type": "level", "value": value}, {"op": "level", "value": value}):
                with self.subTest(value=repr(raw)):
                    self.assertIsNone(parse_move(raw))


class ParseLevelTests(unittest.TestCase):
    def test_accepts_whitelisted_level_shapes(self):
        for value in ("easy", "standard", "expert"):
            with self.subTest(value=value):
                self.assertEqual(parse_level(level_payload(value)), value)
                self.assertEqual(parse_level(f'  {{"action":"level","value":"{value}"}}  '), value)
                self.assertEqual(parse_level({"action": "level", "value": value}), value)
                self.assertEqual(parse_level({"type": "level", "value": value}), value)
                self.assertEqual(parse_level({"op": "level", "value": value}), value)

    def test_rejects_everything_else(self):
        for value in BAD_LEVEL_PAYLOADS:
            with self.subTest(value=repr(value)):
                self.assertIsNone(parse_level(value))

    def test_move_payloads_are_not_level_commands(self):
        for action, index in (("reveal", 40), ("flag", 0), ("chord", 10)):
            with self.subTest(action=action):
                self.assertIsNone(parse_level(payload(action, index)))


class MinesweeperTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(100.0)
        self.game = MinesweeperGame(clock=self.clock)
        self.rng = ProbeRng(2025)
        self.data = self.game.start({}, self.rng)

    # --------------------------------------------------------------- helpers
    def move(self, action, index, data=None, rng=None):
        target = self.data if data is None else data
        return self.game.advance(target, payload(action, index), self.rng if rng is None else rng)

    def reveal(self, index, data=None, rng=None):
        return self.move("reveal", index, data, rng)

    def flag(self, index, data=None, rng=None):
        return self.move("flag", index, data, rng)

    def chord(self, index, data=None, rng=None):
        return self.move("chord", index, data, rng)

    def layout_data(self, layout, first=80, difficulty=DEFAULT_DIFFICULTY):
        rng = ProbeRng(fixed=layout)
        data = self.game.start({}, rng)
        if difficulty != DEFAULT_DIFFICULTY:
            self.game.advance(data, level_payload(difficulty), rng)
        turn = self.game.advance(data, payload("reveal", first), rng)
        return data, rng, turn

    def chord_scene(self, flag_safe=8):
        """Build the MINE_WALL mid-game scene.

        First click 80, every safe cell except 0 and ``flag_safe`` revealed,
        ``flag_safe`` flagged so the cascade skips it.  Cell 10 is a revealed
        "2" next to mines 1 and 9; cell 0 is still covered and safe.
        """
        flags = set() if flag_safe is None else {flag_safe}
        data, rng, _ = self.layout_data(MINE_WALL, first=80)
        for index in sorted(flags):
            self.game.advance(data, payload("flag", index), rng)
        for index in range(CELL_COUNT):
            if index in MINE_WALL or index == 0 or index in flags:
                continue
            if not data["revealed"][index]:
                turn = self.game.advance(data, payload("reveal", index), rng)
                self.assertFalse(turn.finished)
        return data, rng

    def reveal_all_safe(self, data, rng, skip=()):
        last = None
        for index in range(CELL_COUNT):
            if index in data["mine_cells"] or index in skip:
                continue
            if data["revealed"][index] or data["flagged"][index]:
                continue
            last = self.game.advance(data, payload("reveal", index), rng)
            if last.finished:
                break
        return last

    def level(self, value, data=None, rng=None):
        target = self.data if data is None else data
        return self.game.advance(target, level_payload(value), self.rng if rng is None else rng)

    def use_level(self, difficulty, data=None, rng=None):
        """Switch *data* to *difficulty* before its first reveal (no-op if already there)."""
        target = self.data if data is None else data
        if target.get("difficulty", DEFAULT_DIFFICULTY) == difficulty:
            return None
        return self.level(difficulty, data=target, rng=rng)

    def finish_win(self, data, rng):
        """Reveal every safe, unflagged covered cell and return the finishing turn."""
        for index in range(CELL_COUNT):
            if index in data["mine_cells"] or data["revealed"][index] or data["flagged"][index]:
                continue
            turn = self.game.advance(data, payload("reveal", index), rng)
            if turn.finished:
                return turn
        raise AssertionError("no finishing reveal happened")

    def win_after(self, difficulty, seconds, seed=2025, started=100.0, first=40, best_times=None):
        """Win *difficulty* on a fresh game with an injected clock and elapsed *seconds*."""
        clock = FakeClock(started)
        game = MinesweeperGame(clock=clock)
        rng = ProbeRng(seed)
        data = game.start({}, rng)
        if best_times is not None:
            data = game.restart({}, rng, {"best_times": best_times})
        if difficulty != DEFAULT_DIFFICULTY:
            game.advance(data, level_payload(difficulty), rng)
        first_turn = game.advance(data, payload("reveal", first), rng)
        self.assertFalse(first_turn.finished, "scenario should start with a non-final reveal")
        clock.advance(seconds)
        last = None
        for index in range(CELL_COUNT):
            if index in data["mine_cells"] or data["revealed"][index] or data["flagged"][index]:
                continue
            last = game.advance(data, payload("reveal", index), rng)
            if last.finished:
                break
        if last is None or not last.finished:
            raise AssertionError("scenario did not finish with a win")
        return game, data, rng, last, clock

    def assert_public_invariants(self, data=None):
        """Check every public projection invariant for the current state."""
        data = self.data if data is None else data
        view = self.game.public(data)
        ended = view["ended"]
        difficulty = data.get("difficulty", DEFAULT_DIFFICULTY)
        expected_mines = LEVEL_MINES[difficulty]
        expected_safe = CELL_COUNT - expected_mines
        self.assertEqual(view["rows"], ROWS)
        self.assertEqual(view["cols"], COLS)
        self.assertEqual(view["difficulty"], difficulty)
        self.assertEqual(view["difficulty_name"], LEVEL_NAMES[difficulty])
        self.assertEqual(view["mines"], expected_mines)
        self.assertEqual(view["safe_total"], expected_safe)
        self.assertEqual(set(view), BASE_PUBLIC_KEYS | ({"all_mines"} if ended else set()))
        self.assertEqual(len(view["grid"]), CELL_COUNT)
        self.assertEqual(view["flags_used"], sum(1 for value in data["flagged"] if value))
        self.assertEqual(view["flags_left"], expected_mines - view["flags_used"])
        self.assertGreaterEqual(view["flags_left"], 0)
        self.assertEqual(view["revealed_count"], sum(1 for value in data["revealed"] if value))
        self.assertLessEqual(view["revealed_count"], expected_safe)
        self.assertEqual(view["moves"], data["moves"])
        self.assertEqual(view["status"], data["status"])
        self.assertEqual(view["finished"], data["status"] in ("won", "lost", "stopped"))
        self.assertEqual(view["ended"], data["status"] in ("won", "lost"))
        self.assertEqual(view["outcome"], {"won": "puzzle_win", "lost": "puzzle_over",
                                           "stopped": "stopped"}.get(data["status"], ""))
        self.assertEqual(view["started"], data["started_at"] is not None)
        self.assertEqual(view["started_at"], data["started_at"])
        self.assertEqual(view["hint"], data["hint"])
        # Difficulty list: always all three in a fixed order with live bests.
        self.assertEqual(len(view["difficulties"]), len(DIFFICULTY_ORDER))
        best_times = view["best_times"]
        self.assertIsInstance(best_times, dict)
        self.assertEqual(set(best_times), set(DIFFICULTY_ORDER))
        stored_best = data.get("best_times")
        for expected_id, entry in zip(DIFFICULTY_ORDER, view["difficulties"]):
            with self.subTest(difficulty_entry=expected_id):
                self.assertEqual(set(entry), DIFFICULTY_PUBLIC_KEYS)
                self.assertEqual(entry["id"], expected_id)
                self.assertEqual(entry["name"], LEVEL_NAMES[expected_id])
                self.assertEqual(entry["mines"], LEVEL_MINES[expected_id])
                self.assertEqual(entry["safe_total"], CELL_COUNT - LEVEL_MINES[expected_id])
                self.assertEqual(entry["best_time"], best_times[expected_id])
                self.assertTrue(
                    entry["best_time"] is None
                    or (type(entry["best_time"]) is int
                        and MIN_BEST_TIME <= entry["best_time"] <= MAX_BEST_TIME)
                )
                if isinstance(stored_best, dict):
                    self.assertEqual(entry["best_time"], stored_best.get(expected_id))
        self.assertEqual(view["best_time"], best_times[difficulty])
        self.assertEqual(
            view["new_best"],
            data["status"] == "won" and data.get("new_best") is True,
        )
        mine_cells = data["mine_cells"] if data["placed"] else []
        mine_set = set(mine_cells)
        self.assertTrue(isinstance(view["elapsed"], int) and view["elapsed"] >= 0)
        if data["placed"]:
            self.assertEqual(len(mine_set), expected_mines)
        self.assertEqual(view["exploded"], data["exploded"] if ended else None)
        if ended:
            self.assertEqual(view["all_mines"], sorted(mine_set))
        else:
            self.assertNotIn("all_mines", view)

        for index, cell in enumerate(view["grid"]):
            self.assertEqual(set(cell), GRID_KEYS, index)
            self.assertEqual(cell["index"], index)
            self.assertEqual(cell["row"], index // COLS)
            self.assertEqual(cell["col"], index % COLS)
            self.assertEqual(cell["revealed"], data["revealed"][index] is True)
            self.assertEqual(cell["flag"], data["flagged"][index] is True)
            if ended:
                self.assertIs(cell["mine"], index in mine_set)
            else:
                self.assertIsNone(cell["mine"])
            if cell["revealed"]:
                self.assertTrue(data["placed"])
                self.assertNotIn(index, mine_set)
                self.assertEqual(cell["count"], sum(1 for neighbor in NEIGHBORS[index] if neighbor in mine_set))
                self.assertTrue(0 <= cell["count"] <= 8)
            else:
                self.assertIsNone(cell["count"])

        event = view["last_event"]
        self.assertTrue(set(event).issubset(EVENT_KEYS), event)
        self.assertEqual(event["type"], data["last_event"]["type"])
        if "new_best" in event:
            self.assertIs(event["new_best"], data["last_event"].get("new_best"))
        if data["hint"] is not None:
            hint = data["hint"]
            self.assertIn(data["status"], ("playing",))
            self.assertIsInstance(hint, int)
            self.assertFalse(data["revealed"][hint])
            self.assertFalse(data["flagged"][hint])
            self.assertNotIn(hint, mine_set)
            self.assertEqual(event["type"], "hint")
            self.assertEqual(event["index"], hint)
        else:
            self.assertNotEqual(event["type"], "hint")
        if not ended and event["type"] in ("reveal", "chord", "win"):
            for index in event.get("indices", []):
                self.assertTrue(data["revealed"][index])
                self.assertNotIn(index, mine_set)

        json.dumps(view, ensure_ascii=False, allow_nan=False)
        return view

    def uncovered_safe(self, data, skip=()):
        return [index for index in range(CELL_COUNT)
                if index not in skip and not data["revealed"][index]
                and not data["flagged"][index] and index not in data["mine_cells"]]

    def assert_unchanged(self, snapshot, data=None, rng=None, calls=None):
        data = self.data if data is None else data
        self.assertEqual(data, snapshot)
        if calls is not None:
            self.assertEqual(rng.calls, calls)


class InitialAndPlacementTests(MinesweeperTestCase):
    def test_start_state_is_complete_and_unplaced(self):
        self.assertEqual(set(self.data), STATE_KEYS)
        self.assertEqual(self.data["rows"], ROWS)
        self.assertEqual(self.data["cols"], COLS)
        self.assertEqual(self.data["difficulty"], "standard")
        self.assertEqual(DEFAULT_DIFFICULTY, "standard")
        self.assertEqual(self.data["mines"], MINES)
        self.assertIsNone(self.data["mine_cells"])
        self.assertFalse(self.data["placed"])
        self.assertEqual(self.data["revealed"], [False] * CELL_COUNT)
        self.assertEqual(self.data["flagged"], [False] * CELL_COUNT)
        self.assertEqual(self.data["status"], "ready")
        self.assertIsNone(self.data["started_at"])
        self.assertIsNone(self.data["ended_at"])
        self.assertIsNone(self.data["paused_at"])
        self.assertIsNone(self.data["hint"])
        self.assertEqual(self.data["hint_count"], 0)
        self.assertEqual(self.data["moves"], 0)
        self.assertIsNone(self.data["exploded"])
        self.assertEqual(self.data["best_times"], NO_BEST)
        self.assertFalse(self.data["new_best"])
        self.assertEqual(self.data["event_seq"], 0)
        self.assertEqual(self.data["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(self.rng.calls, 0)
        json.dumps(self.data, ensure_ascii=False, allow_nan=False)

    def test_start_and_restart_do_not_consume_rng(self):
        rng = ExplodingRng()
        data = self.game.start({}, rng)
        self.assertEqual(rng.calls, 0)
        self.assertIsNone(data["mine_cells"])
        view = self.game.public(data)
        again = self.game.restart({}, rng, view)
        self.assertEqual(rng.calls, 0)
        self.assertIsNone(again["mine_cells"])
        self.assertFalse(again["placed"])
        self.assertEqual(self.game.public(again), view)
        self.assert_public_invariants(again)

    def test_start_returns_independent_fresh_states(self):
        first = self.game.start({}, ExplodingRng())
        second = self.game.start({}, ExplodingRng())
        self.assertEqual(first, second)
        first["revealed"][0] = True
        first["flagged"][1] = True
        self.assertFalse(second["revealed"][0])
        self.assertFalse(second["flagged"][1])

    def test_initial_public_view_is_safe(self):
        view = self.assert_public_invariants()
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["difficulty"], "standard")
        self.assertEqual(view["difficulty_name"], "标准")
        self.assertEqual(
            view["difficulties"],
            [
                {"id": "easy", "name": "轻松", "mines": 8, "safe_total": 73, "best_time": None},
                {"id": "standard", "name": "标准", "mines": 10, "safe_total": 71, "best_time": None},
                {"id": "expert", "name": "挑战", "mines": 13, "safe_total": 68, "best_time": None},
            ],
        )
        self.assertIsNone(view["best_time"])
        self.assertEqual(view["best_times"], NO_BEST)
        self.assertIs(view["new_best"], False)
        self.assertFalse(view["started"])
        self.assertFalse(view["finished"])
        self.assertFalse(view["ended"])
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["hint"])
        self.assertEqual(view["revealed_count"], 0)
        self.assertEqual(view["flags_left"], MINES)
        self.assertTrue(all(cell["revealed"] is False for cell in view["grid"]))
        self.assertTrue(all(cell["flag"] is False for cell in view["grid"]))
        self.assertTrue(all(cell["count"] is None for cell in view["grid"]))
        self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
        self.assertNotIn("all_mines", view)

    def test_every_first_click_position_is_safe(self):
        for index in range(CELL_COUNT):
            with self.subTest(index=index):
                clock = FakeClock(250.0)
                game = MinesweeperGame(clock=clock)
                rng = ProbeRng(seed=500 + index)
                data = game.start({}, rng)
                turn = game.advance(data, payload("reveal", index), rng)
                self.assertEqual(rng.calls, 1)
                self.assertTrue(data["placed"])
                self.assertEqual(data["started_at"], 250.0)
                self.assertEqual(data["status"], "playing" if not turn.finished else "won")
                self.assertEqual(turn.outcome, "puzzle_win" if turn.finished else "")
                mine_set = set(data["mine_cells"])
                self.assertEqual(len(data["mine_cells"]), MINES)
                self.assertEqual(len(mine_set), MINES)
                self.assertTrue(all(isinstance(cell, int) and 0 <= cell < CELL_COUNT for cell in data["mine_cells"]))
                self.assertTrue(mine_set.isdisjoint(SAFE_ZONES[index]))
                self.assertTrue(data["revealed"][index])
                for neighbor in NEIGHBORS[index]:
                    self.assertNotIn(neighbor, mine_set)
                    self.assertTrue(data["revealed"][neighbor])
                self.assertEqual(data["last_event"]["seq"], 1)
                if not turn.finished:
                    self.assertEqual(data["last_event"]["type"], "reveal")
                    self.assertEqual(data["last_event"]["indices"][0], index)
                    self.assertEqual(data["last_event"]["index"], index)
                    self.assertTrue(data["last_event"].get("first"))
                view = game.public(data)
                self.assertEqual(view["grid"][index]["count"], 0)
                self.assertFalse(view["ended"])
                self.assertNotIn("all_mines", view)
                self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))

    def test_first_reveal_uses_rng_once_and_is_reproducible(self):
        first_clock = FakeClock(50.0)
        first_game = MinesweeperGame(clock=first_clock)
        first_rng = ProbeRng(seed=99)
        first = first_game.start({}, first_rng)
        first_game.advance(first, payload("reveal", 40), first_rng)
        first_game.advance(first, payload("flag", 0), first_rng)
        first_game.hint(first)
        second_clock = FakeClock(50.0)
        second_game = MinesweeperGame(clock=second_clock)
        second_rng = ProbeRng(seed=99)
        second = second_game.start({}, second_rng)
        second_game.advance(second, payload("reveal", 40), second_rng)
        second_game.advance(second, payload("flag", 0), second_rng)
        second_game.hint(second)
        self.assertEqual(first_rng.calls, 1)
        self.assertEqual(second_rng.calls, 1)
        self.assertEqual(first["mine_cells"], second["mine_cells"])
        self.assertEqual(first["revealed"], second["revealed"])
        self.assertEqual(first["last_event"], second["last_event"])

    def test_first_reveal_spreads_through_zero_region_with_counts(self):
        data, rng, turn = self.layout_data(MINE_WALL, first=80)
        self.assertFalse(turn.finished)
        self.assertEqual(rng.calls, 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["mine_cells"], sorted(MINE_WALL))
        self.assertEqual(data["last_event"]["type"], "reveal")
        self.assertTrue(data["last_event"]["first"])
        self.assertEqual(data["last_event"]["index"], 80)
        self.assertIn(80, data["last_event"]["indices"])
        # A zero with neighbours is always a cascade, never a single cell.
        self.assertGreater(len(data["last_event"]["indices"]), 1)
        self.assertTrue(data["revealed"][80])
        # 19 is revealed by the cascade and touches exactly one mine (9).
        self.assertTrue(data["revealed"][19])
        self.assertEqual(self.game.public(data)["grid"][19]["count"], 1)
        # Flood closure: every revealed zero has all non-flagged neighbours open.
        for index in range(CELL_COUNT):
            if not data["revealed"][index]:
                continue
            count = sum(1 for neighbor in NEIGHBORS[index] if neighbor in MINE_WALL)
            if count == 0:
                for neighbor in NEIGHBORS[index]:
                    self.assertTrue(data["revealed"][neighbor], (index, neighbor))
        self.assert_public_invariants(data)

    def test_revealed_number_does_not_cascade(self):
        data, rng, _ = self.layout_data(MINE_WALL, first=80)
        self.assertFalse(data["revealed"][10])
        before = sum(1 for value in data["revealed"] if value)
        turn = self.reveal(10, data=data, rng=rng)
        self.assertFalse(turn.finished)
        self.assertEqual(sum(1 for value in data["revealed"] if value), before + 1)
        self.assertEqual(data["last_event"]["type"], "reveal")
        self.assertEqual(data["last_event"]["indices"], [10])
        self.assertEqual(data["last_event"]["index"], 10)
        public = self.assert_public_invariants(data)
        self.assertEqual(public["grid"][10]["count"], 2)

    def test_flagged_cell_is_skipped_by_the_first_cascade(self):
        data = self.game.start({}, ProbeRng(fixed=MINE_WALL))
        rng = ProbeRng(fixed=MINE_WALL)
        self.game.advance(data, payload("flag", 19), rng)
        self.assertEqual(rng.calls, 0)
        turn = self.game.advance(data, payload("reveal", 80), rng)
        self.assertFalse(turn.finished)
        self.assertTrue(data["flagged"][19])
        self.assertFalse(data["revealed"][19])
        self.assertTrue(data["revealed"][18])
        self.assertEqual(sum(1 for value in data["revealed"] if value), 41)
        public = self.assert_public_invariants(data)
        self.assertEqual(public["flags_left"], MINES - 1)
        self.assertTrue(public["grid"][19]["flag"])
        self.assertIsNone(public["grid"][19]["count"])

    def test_first_click_can_clear_the_whole_board(self):
        data, rng, turn = self.layout_data(MINE_TOP, first=40)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["last_event"]["type"], "win")
        self.assertTrue(data["last_event"]["first"])
        self.assertEqual(data["last_event"]["cause"], "reveal")
        self.assertEqual(sum(1 for value in data["revealed"] if value), SAFE_TOTAL)
        public = self.assert_public_invariants(data)
        self.assertTrue(public["ended"])
        self.assertTrue(public["finished"])
        self.assertEqual(public["all_mines"], sorted(MINE_TOP))
        self.assertEqual(public["flags_used"], MINES)
        self.assertEqual(public["flags_left"], 0)
        for index in MINE_TOP:
            self.assertTrue(public["grid"][index]["flag"])
            self.assertTrue(public["grid"][index]["mine"])


class FlagTests(MinesweeperTestCase):
    def test_flag_and_unflag_toggle_without_starting_timer_or_rng(self):
        self.assertEqual(self.rng.calls, 0)
        turn = self.flag(8)
        self.assertFalse(turn.finished)
        self.assertTrue(self.data["flagged"][8])
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.data["event_seq"], 1)
        self.assertEqual(self.data["last_event"], {"seq": 1, "type": "flag", "index": 8, "flagged": True})
        self.assertEqual(self.data["status"], "ready")
        self.assertIsNone(self.data["started_at"])
        self.assertEqual(self.rng.calls, 0)
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_left"], MINES - 1)
        self.assertEqual(view["flags_used"], 1)
        self.assertTrue(view["grid"][8]["flag"])
        self.assertFalse(view["started"])

        turn = self.flag(8)
        self.assertFalse(turn.finished)
        self.assertFalse(self.data["flagged"][8])
        self.assertEqual(self.data["moves"], 2)
        self.assertEqual(self.data["last_event"], {"seq": 2, "type": "unflag", "index": 8, "flagged": False})
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_left"], MINES)
        self.assertFalse(view["grid"][8]["flag"])
        self.assertEqual(self.rng.calls, 0)

    def test_flag_limit_is_ten_and_rejects_without_changes(self):
        for index in range(MINES):
            turn = self.flag(index)
            self.assertFalse(turn.finished)
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_used"], MINES)
        self.assertEqual(view["flags_left"], 0)
        snapshot = copy.deepcopy(self.data)
        turn = self.flag(20)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, 0)
        self.assertIn("用完", turn.facts)
        # Removing one flag is always allowed, even with every flag in use.
        turn = self.flag(0)
        self.assertFalse(self.data["flagged"][0])
        self.assertEqual(sum(1 for value in self.data["flagged"] if value), MINES - 1)
        self.assertEqual(self.game.public(self.data)["flags_left"], 1)
        turn = self.flag(20)
        self.assertTrue(self.data["flagged"][20])
        self.assertEqual(sum(1 for value in self.data["flagged"] if value), MINES)
        self.assert_public_invariants()

    def test_flag_limit_after_first_reveal(self):
        self.reveal(40)
        candidates = [index for index in range(CELL_COUNT) if not self.data["revealed"][index]]
        for index in candidates[:MINES]:
            self.assertFalse(self.flag(index).finished)
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_left"], 0)
        snapshot = copy.deepcopy(self.data)
        turn = self.flag(candidates[MINES])
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertIn("用完", turn.facts)

    def test_revealed_cell_cannot_be_flagged(self):
        self.reveal(40)
        self.game.hint(self.data)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        for index in (40, *NEIGHBORS[40]):
            if not self.data["revealed"][index]:
                continue
            turn = self.flag(index)
            self.assertFalse(turn.finished)
            self.assertEqual(self.data, snapshot)
            self.assertEqual(self.rng.calls, calls)
            self.assertIn("不能插旗", turn.facts)
        self.assertIsNotNone(self.data["hint"])
        self.assert_public_invariants()

    def test_flagged_cell_cannot_be_revealed(self):
        self.flag(8)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        turn = self.reveal(8)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)
        self.assertIn("小旗", turn.facts)

        # Also after placement: a flag is not a reveal and blocks the cell.
        self.reveal(40)
        self.flag(0)
        snapshot = copy.deepcopy(self.data)
        turn = self.reveal(0)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertIn("小旗", turn.facts)
        self.assertFalse(self.data["revealed"][0])
        self.assert_public_invariants()

    def test_flagging_before_first_click_is_kept_after_placement(self):
        self.flag(19)
        self.flag(7)
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_used"], 2)
        self.assertFalse(view["started"])
        self.reveal(80)
        view = self.assert_public_invariants()
        self.assertTrue(view["started"])
        self.assertEqual(view["flags_used"], 2)
        self.assertTrue(view["grid"][19]["flag"])
        self.assertTrue(view["grid"][7]["flag"])
        self.assertEqual(self.rng.calls, 1)

    def test_flagging_a_flagged_first_click_cell_keeps_mines_unplaced(self):
        self.flag(40)
        snapshot = copy.deepcopy(self.data)
        turn = self.reveal(40)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, 0)
        self.assertFalse(self.data["placed"])
        # A different first click places the minefield; the flag stays put.
        turn = self.reveal(39)
        self.assertEqual(self.rng.calls, 1)
        self.assertTrue(self.data["placed"])
        self.assertTrue(self.data["flagged"][40])
        self.assertFalse(self.data["revealed"][40])
        self.assertNotIn(40, self.data["mine_cells"])
        self.assert_public_invariants()


class RevealTests(MinesweeperTestCase):
    def test_revealing_a_mine_ends_the_game(self):
        data, rng, _ = self.layout_data(MINE_WALL, first=80)
        self.assertFalse(data["revealed"][30])
        turn = self.reveal(30, data=data, rng=rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(data["status"], "lost")
        self.assertEqual(data["exploded"], 30)
        self.assertEqual(data["last_event"]["type"], "hit_mine")
        self.assertEqual(data["last_event"]["index"], 30)
        self.assertEqual(data["last_event"]["cause"], "reveal")
        self.assertEqual(data["last_event"]["indices"], [])
        self.assertFalse(data["revealed"][30])
        public = self.assert_public_invariants(data)
        self.assertTrue(public["ended"])
        self.assertTrue(public["finished"])
        self.assertEqual(public["outcome"], "puzzle_over")
        self.assertEqual(public["exploded"], 30)
        self.assertEqual(public["all_mines"], sorted(MINE_WALL))
        self.assertTrue(public["grid"][30]["mine"])
        self.assertFalse(public["grid"][30]["revealed"])

    def test_moves_after_loss_are_noops(self):
        data, rng, _ = self.layout_data(MINE_WALL, first=80)
        self.reveal(30, data=data, rng=rng)
        snapshot = copy.deepcopy(data)
        for action, index in (("reveal", 0), ("flag", 0), ("chord", 10)):
            turn = self.move(action, index, data=data, rng=rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data, snapshot)
        self.assertEqual(rng.calls, 1)
        self.assert_public_invariants(data)

    def test_reveal_on_already_revealed_cells_is_idempotent(self):
        self.reveal(40)
        revealed_indices = [index for index, value in enumerate(self.data["revealed"]) if value]
        self.assertTrue(revealed_indices)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        for index in (revealed_indices[0], 40, revealed_indices[-1], 40):
            turn = self.reveal(index)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)
            self.assertEqual(self.data, snapshot)
            self.assertEqual(self.rng.calls, calls)
            self.assertIn("已经翻开", turn.facts)
        self.assert_public_invariants()

    def test_winning_by_revealing_every_safe_cell(self):
        data, rng, _ = self.layout_data(MINE_WALL, first=80)
        before = sum(1 for value in data["revealed"] if value)
        self.assertGreater(before, 0)
        for index in range(CELL_COUNT):
            if index in MINE_WALL or index == 0:
                continue
            if not data["revealed"][index]:
                turn = self.reveal(index, data=data, rng=rng)
                self.assertFalse(turn.finished)
        self.assertEqual(sum(1 for value in data["revealed"] if value), SAFE_TOTAL - 1)
        self.assertEqual(data["status"], "playing")
        turn = self.reveal(0, data=data, rng=rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["last_event"]["type"], "win")
        self.assertEqual(data["last_event"]["cause"], "reveal")
        self.assertEqual(data["ended_at"], 100.0)
        self.assertEqual(sum(1 for value in data["revealed"] if value), SAFE_TOTAL)
        for index in MINE_WALL:
            self.assertTrue(data["flagged"][index])
        public = self.assert_public_invariants(data)
        self.assertTrue(public["ended"])
        self.assertEqual(public["outcome"], "puzzle_win")
        self.assertEqual(public["revealed_count"], SAFE_TOTAL)
        self.assertEqual(public["flags_left"], 0)
        self.assertEqual(public["flags_used"], MINES)
        self.assertIsNone(public["exploded"])

    def test_win_does_not_trigger_while_a_safe_cell_is_still_flagged(self):
        data, rng = self.chord_scene(flag_safe=8)
        # Flags on the two real mines around cell 10, plus safe cell 8.
        self.flag(1, data=data, rng=rng)
        self.flag(9, data=data, rng=rng)
        turn = self.chord(10, data=data, rng=rng)
        self.assertFalse(turn.finished)
        self.assertEqual(sum(1 for value in data["revealed"] if value), SAFE_TOTAL - 1)
        self.assertEqual(data["status"], "playing")
        self.assertTrue(data["flagged"][8])
        self.assertFalse(data["revealed"][8])
        # Unflagging the safe cell clears the way; it must still be revealed.
        self.assertFalse(self.flag(8, data=data, rng=rng).finished)
        turn = self.reveal(8, data=data, rng=rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assert_public_invariants(data)


class ChordTests(MinesweeperTestCase):
    def test_chord_requires_a_revealed_cell(self):
        self.flag(8)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        turn = self.chord(40)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)
        self.assertIn("还没有翻开", turn.facts)
        self.assertTrue(self.data["flagged"][8])

    def test_chord_requires_exact_flag_count(self):
        data, rng = self.chord_scene(flag_safe=8)
        # Cell 10 is a revealed 2; no flags around it yet.
        snapshot = copy.deepcopy(data)
        turn = self.chord(10, data=data, rng=rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, snapshot)
        self.assertIn("旗数等于数字", turn.facts)
        # One flag is still wrong for a "2".
        self.flag(1, data=data, rng=rng)
        snapshot = copy.deepcopy(data)
        turn = self.chord(10, data=data, rng=rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, snapshot)
        self.assertIn("旗数等于数字", turn.facts)
        # A second flag unlocks chord, but the flag on safe cell 8 is fine.
        self.flag(9, data=data, rng=rng)
        turn = self.chord(10, data=data, rng=rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["last_event"]["type"], "chord")
        self.assertEqual(data["last_event"]["index"], 10)
        self.assertEqual(data["last_event"]["indices"], [0])
        self.assertTrue(data["revealed"][0])

    def test_chord_on_a_zero_cell_is_a_noop(self):
        self.reveal(40)
        self.game.hint(self.data)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        zero_index = next(index for index, value in enumerate(self.data["revealed"])
                          if value and self.game.public(self.data)["grid"][index]["count"] == 0)
        turn = self.chord(zero_index)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)
        self.assertIsNotNone(self.data["hint"])
        self.assertIn("空格", turn.facts)

    def test_chord_opens_all_unflagged_neighbours(self):
        # Build MINE_WALL with 8 flagged (safe, blocks the win).  Flag safe
        # neighbour 2 of the revealed "2" at cell 10 first so the cascade skips
        # it, then remove that flag: cells 0 and 2 are both covered and safe.
        rng = ProbeRng(fixed=MINE_WALL)
        data = self.game.start({}, rng)
        self.game.advance(data, payload("reveal", 80), rng)
        for index in (2, 8):
            self.game.advance(data, payload("flag", index), rng)
        for index in range(CELL_COUNT):
            if index in MINE_WALL or index in (0, 2, 8):
                continue
            if not data["revealed"][index]:
                self.assertFalse(self.game.advance(data, payload("reveal", index), rng).finished)
        self.assertTrue(data["flagged"][2])
        self.assertTrue(data["flagged"][8])
        self.assertFalse(data["revealed"][2])
        self.assertFalse(self.game.advance(data, payload("flag", 2), rng).finished)
        self.assertFalse(data["revealed"][0])
        self.assertFalse(data["revealed"][2])
        self.assertTrue(data["revealed"][10])
        self.assertEqual(sum(1 for value in data["revealed"] if value), SAFE_TOTAL - 3)
        self.flag(1, data=data, rng=rng)
        self.flag(9, data=data, rng=rng)
        self.assertEqual(sum(1 for neighbor in NEIGHBORS[10] if data["flagged"][neighbor]), 2)
        turn = self.chord(10, data=data, rng=rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["last_event"]["type"], "chord")
        self.assertEqual(data["last_event"]["indices"], [0, 2])
        self.assertTrue(data["revealed"][0])
        self.assertTrue(data["revealed"][2])
        self.assertEqual(sum(1 for value in data["revealed"] if value), SAFE_TOTAL - 1)
        self.assertEqual(data["status"], "playing")
        self.assert_public_invariants(data)

    def test_chord_with_a_wrong_flag_hits_an_unflagged_mine(self):
        data, rng = self.chord_scene(flag_safe=8)
        self.assertTrue(data["revealed"][10])
        self.assertEqual(data["status"], "playing")
        self.assertEqual(sum(1 for value in data["revealed"] if value), SAFE_TOTAL - 2)
        # Cell 10 is "2"; flag safe cell 0 and mine 1 -> two flags, but mine 9
        # stays unflagged, so the chord must detonate it.
        self.flag(0, data=data, rng=rng)
        self.flag(1, data=data, rng=rng)
        turn = self.chord(10, data=data, rng=rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(data["status"], "lost")
        self.assertEqual(data["exploded"], 9)
        self.assertEqual(data["last_event"]["type"], "hit_mine")
        self.assertEqual(data["last_event"]["index"], 9)
        self.assertEqual(data["last_event"]["from"], 10)
        self.assertEqual(data["last_event"]["cause"], "chord")
        self.assertFalse(data["revealed"][9])
        self.assertFalse(data["revealed"][0])
        public = self.assert_public_invariants(data)
        self.assertTrue(public["ended"])
        self.assertEqual(public["outcome"], "puzzle_over")
        self.assertEqual(public["exploded"], 9)
        self.assertEqual(public["all_mines"], sorted(MINE_WALL))
        self.assertFalse(public["grid"][0]["mine"])
        self.assertTrue(public["grid"][0]["flag"])
        self.assertTrue(public["grid"][1]["mine"])
        self.assertTrue(public["grid"][1]["flag"])
        self.assertTrue(public["grid"][9]["mine"])
        self.assertFalse(public["grid"][9]["flag"])

    def test_chord_clears_hint_and_finishes_the_board(self):
        data, rng = self.chord_scene(flag_safe=None)
        self.assertFalse(data["revealed"][0])
        self.assertTrue(data["revealed"][10])
        self.flag(1, data=data, rng=rng)
        self.flag(9, data=data, rng=rng)
        self.game.hint(data)
        self.assertEqual(data["hint"], 0)
        turn = self.chord(10, data=data, rng=rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIsNone(data["hint"])
        self.assertEqual(data["last_event"]["type"], "win")
        self.assertEqual(data["last_event"]["cause"], "chord")
        self.assertEqual(data["last_event"]["index"], 10)
        self.assertEqual(data["last_event"]["indices"], [0])
        public = self.assert_public_invariants(data)
        self.assertEqual(public["all_mines"], sorted(MINE_WALL))
        self.assertEqual(public["revealed_count"], SAFE_TOTAL)
        self.assertEqual(public["flags_left"], 0)

    def test_chord_invalid_keeps_hint(self):
        data, rng = self.chord_scene(flag_safe=None)
        self.game.hint(data)
        hint = data["hint"]
        self.assertIsNotNone(hint)
        snapshot = copy.deepcopy(data)
        turn = self.chord(10, data=data, rng=rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, snapshot)
        self.assertEqual(data["hint"], hint)


class HintTests(MinesweeperTestCase):
    def test_hint_before_first_reveal_changes_nothing(self):
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        turn = self.game.hint(self.data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)
        self.assertIsNone(self.data["hint"])
        self.assertIn("第一格", turn.facts)
        # Even after pre-game flags there is no minefield to point at.
        self.flag(8)
        snapshot = copy.deepcopy(self.data)
        turn = self.game.hint(self.data)
        self.assertEqual(self.data, snapshot)
        self.assertIsNone(self.data["hint"])
        self.assertEqual(self.rng.calls, 0)

    def test_hint_marks_a_safe_cell_without_changing_the_board(self):
        self.reveal(40)
        self.flag(0)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        turn = self.game.hint(self.data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(self.rng.calls, calls)
        hint = self.data["hint"]
        self.assertIsInstance(hint, int)
        self.assertTrue(0 <= hint < CELL_COUNT)
        self.assertFalse(self.data["revealed"][hint])
        self.assertFalse(self.data["flagged"][hint])
        self.assertNotIn(hint, self.data["mine_cells"])
        self.assertNotEqual(hint, 0)
        for key in ("revealed", "flagged", "mine_cells", "placed", "status", "started_at",
                    "ended_at", "moves", "exploded", "rows", "cols", "mines"):
            self.assertEqual(self.data[key], snapshot[key], key)
        self.assertEqual(self.data["hint_count"], snapshot["hint_count"] + 1)
        self.assertEqual(self.data["event_seq"], snapshot["event_seq"] + 1)
        self.assertEqual(self.data["last_event"]["type"], "hint")
        self.assertEqual(self.data["last_event"]["index"], hint)
        self.assertIn(position(hint), turn.facts)
        public = self.assert_public_invariants()
        self.assertEqual(public["hint"], hint)
        self.assertEqual(public["last_event"]["type"], "hint")
        self.assertFalse(public["ended"])
        self.assertTrue(all(cell["mine"] is None for cell in public["grid"]))
        self.assertNotIn("all_mines", public)

    def test_hint_rotates_between_safe_cells(self):
        self.reveal(40)
        turn = self.game.hint(self.data)
        first = self.data["hint"]
        self.assertNotEqual(first, 40)
        turn = self.game.hint(self.data)
        second = self.data["hint"]
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertNotEqual(first, second)
        for index in (first, second):
            self.assertFalse(self.data["revealed"][index])
            self.assertFalse(self.data["flagged"][index])
            self.assertNotIn(index, self.data["mine_cells"])
        self.assertEqual(self.data["hint_count"], 2)
        self.assertEqual(self.rng.calls, 1)
        self.assert_public_invariants()

    def test_revealing_the_hinted_cell_is_safe_and_clears_the_hint(self):
        self.reveal(40)
        self.game.hint(self.data)
        hint = self.data["hint"]
        turn = self.reveal(hint)
        self.assertFalse(turn.finished)
        self.assertTrue(self.data["revealed"][hint])
        self.assertIsNone(self.data["hint"])
        self.assert_public_invariants()

    def test_flagging_and_unflagging_clear_the_hint(self):
        self.reveal(40)
        target = next(index for index in self.uncovered_safe(self.data) if index != 40)
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        # Flag a covered cell other than any hinted candidate is not required;
        # even flagging the hinted cell itself is a legal move and clears it.
        self.flag(target)
        self.assertIsNone(self.data["hint"])
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.flag(target)
        self.assertIsNone(self.data["hint"])
        self.assertFalse(self.data["flagged"][target])
        self.assert_public_invariants()

    def test_revealing_another_safe_cell_clears_the_hint(self):
        self.reveal(40)
        self.game.hint(self.data)
        hint = self.data["hint"]
        target = next(index for index in self.uncovered_safe(self.data)
                      if index != hint and index != 40)
        turn = self.reveal(target)
        self.assertIsNone(self.data["hint"])
        self.assertTrue(self.data["revealed"][target])
        self.assertNotEqual(turn.outcome, "puzzle_over")
        self.assert_public_invariants()

    def test_invalid_actions_keep_the_hint(self):
        self.reveal(40)
        self.flag(0)
        self.game.hint(self.data)
        hint = self.data["hint"]
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        # Reveal on a flagged cell, flag on a revealed cell, chord with the
        # wrong flag count, a zero cell chord and malformed payloads are all
        # non-legal operations and must leave both board and hint untouched.
        for action, index in (("reveal", 0), ("flag", 40)):
            turn = self.move(action, index)
            self.assertFalse(turn.finished)
            self.assertEqual(self.data, snapshot)
        for raw in ('{"action":"chord","index":10}', '{"action":"reveal","index":40}', "not json"):
            turn = self.game.advance(self.data, raw, self.rng)
            self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)
        self.assertEqual(self.data["hint"], hint)
        self.assert_public_invariants()

    def test_hint_after_win_loss_or_stop_does_not_change_state(self):
        # Stopped.
        self.reveal(40)
        self.game.concede(self.data)
        snapshot = copy.deepcopy(self.data)
        self.game.hint(self.data)
        self.assertEqual(self.data, snapshot)
        self.assertIsNone(self.data["hint"])
        # Lost.
        lost = self.game.start({}, self.rng)
        self.game.advance(lost, payload("reveal", 40), self.rng)
        mine = next(index for index in lost["mine_cells"] if not lost["revealed"][index])
        self.game.advance(lost, payload("reveal", mine), self.rng)
        snapshot = copy.deepcopy(lost)
        turn = self.game.hint(lost)
        self.assertIsInstance(turn, Turn)
        self.assertEqual(lost, snapshot)
        # Won.
        won, rng, _ = self.layout_data(MINE_TOP, first=40)
        snapshot = copy.deepcopy(won)
        self.game.hint(won)
        self.assertEqual(won, snapshot)

    def test_hint_never_lands_on_a_flagged_or_mine_cell(self):
        self.reveal(40)
        # Flag an arbitrary covered cell, which may or may not be a mine.
        self.flag(0)
        for _ in range(4):
            self.game.hint(self.data)
            hint = self.data["hint"]
            self.assertNotIn(hint, self.data["mine_cells"])
            self.assertFalse(self.data["flagged"][hint])
            self.assertFalse(self.data["revealed"][hint])
            self.assertNotEqual(hint, 0)
        self.assert_public_invariants()


class PublicSafetyTests(MinesweeperTestCase):
    def test_public_never_leaks_mines_while_playing(self):
        self.assert_public_invariants()
        self.flag(0)
        self.assert_public_invariants()
        self.reveal(40)
        self.game.hint(self.data)
        view = self.assert_public_invariants()
        self.assertFalse(view["ended"])
        self.assertNotIn("all_mines", view)
        self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
        # Reveal some more safe cells, flag some more, then check again.
        for index in self.uncovered_safe(self.data)[:5]:
            if index == self.data["hint"]:
                continue
            self.reveal(index)
            self.assert_public_invariants()
        self.flag(1)
        self.flag(2)
        view = self.assert_public_invariants()
        self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
        self.assertNotIn("all_mines", view)

    def test_public_does_not_expose_private_field_names(self):
        serialized_ready = json.dumps(self.game.public(self.data), ensure_ascii=False)
        self.reveal(40)
        self.game.hint(self.data)
        serialized_playing = json.dumps(self.game.public(self.data), ensure_ascii=False)
        for text in (serialized_ready, serialized_playing):
            for forbidden in ("mine_cells", "placed", "event_seq", "hint_count", "ended_at", "rng", "all_mines"):
                self.assertNotIn(forbidden, text)
        # Stopped rounds keep the minefield hidden as well.
        self.game.concede(self.data)
        serialized_stopped = json.dumps(self.game.public(self.data), ensure_ascii=False)
        for forbidden in ("mine_cells", "placed", "event_seq", "hint_count", "ended_at", "rng", "all_mines"):
            self.assertNotIn(forbidden, serialized_stopped)
        self.assertTrue(all(cell["mine"] is None for cell in self.game.public(self.data)["grid"]))

    def test_stopped_view_keeps_mines_hidden(self):
        self.reveal(40)
        self.flag(0)
        self.game.hint(self.data)
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = self.assert_public_invariants()
        self.assertTrue(view["finished"])
        self.assertFalse(view["ended"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertNotIn("all_mines", view)
        self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
        self.assertIsNone(view["exploded"])
        self.assertIsNone(view["hint"])

    def test_lost_view_reveals_all_mines_only_at_the_end(self):
        self.reveal(40)
        self.assertNotIn("all_mines", self.game.public(self.data))
        self.assertTrue(all(cell["mine"] is None for cell in self.game.public(self.data)["grid"]))
        mine = next(index for index in self.data["mine_cells"] if not self.data["revealed"][index])
        turn = self.reveal(mine)
        self.assertEqual(turn.outcome, "puzzle_over")
        view = self.assert_public_invariants()
        self.assertTrue(view["ended"])
        self.assertEqual(view["all_mines"], sorted(self.data["mine_cells"]))
        self.assertTrue(all(cell["mine"] is not None for cell in view["grid"]))
        self.assertEqual(sum(1 for cell in view["grid"] if cell["mine"]), MINES)
        self.assertEqual(view["exploded"], mine)
        self.assertTrue(view["grid"][mine]["mine"])

    def test_won_view_reveals_all_mines_and_marks_them(self):
        data, rng, turn = self.layout_data(MINE_TOP, first=40)
        self.assertTrue(turn.finished)
        view = self.assert_public_invariants(data)
        self.assertTrue(view["ended"])
        self.assertEqual(view["all_mines"], sorted(MINE_TOP))
        self.assertEqual(sum(1 for cell in view["grid"] if cell["mine"]), MINES)
        self.assertTrue(all(cell["flag"] for cell in view["grid"] if cell["mine"]))
        self.assertEqual(view["flags_left"], 0)

    def test_ai_viewer_gets_the_same_safe_projection(self):
        self.reveal(40)
        self.assertEqual(self.game.public(self.data), self.game.public(self.data, "ai"))
        self.game.hint(self.data)
        self.assertEqual(self.game.public(self.data, "ai"), self.game.public(self.data, "human"))

    def test_last_event_seq_only_advances_on_legal_changes(self):
        view = self.game.public(self.data)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.flag(8)
        view = self.game.public(self.data)
        self.assertEqual(view["last_event"]["seq"], 1)
        self.assertEqual(view["last_event"]["type"], "flag")
        bad = copy.deepcopy(self.data)
        self.game.advance(self.data, "not json", self.rng)
        self.assertEqual(self.data, bad)
        self.reveal(40)
        view = self.game.public(self.data)
        self.assertEqual(view["last_event"]["seq"], 2)
        self.assertEqual(view["last_event"]["type"], "reveal")
        self.assertTrue(view["last_event"]["first"])
        self.game.hint(self.data)
        view = self.game.public(self.data)
        self.assertEqual(view["last_event"]["seq"], 3)
        self.assertEqual(view["last_event"]["type"], "hint")
        self.game.advance(self.data, '{"action":"flag","index":40}', self.rng)
        self.assertEqual(self.data["event_seq"], 3)
        self.assert_public_invariants()

    def test_invalid_payloads_do_not_touch_ready_state_or_rng(self):
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        for bad in BAD_PAYLOADS:
            with self.subTest(bad=repr(bad)):
                turn = self.game.advance(self.data, bad, self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertEqual(self.data, snapshot)
                self.assertEqual(self.rng.calls, calls)
        self.assertEqual(self.rng.calls, 0)
        self.assert_public_invariants()

    def test_invalid_payloads_do_not_touch_midgame_state_or_hint(self):
        self.reveal(40)
        self.flag(8)
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        for bad in BAD_PAYLOADS:
            with self.subTest(bad=repr(bad)):
                turn = self.game.advance(self.data, bad, self.rng)
                self.assertFalse(turn.finished)
                self.assertEqual(self.data, snapshot)
                self.assertEqual(self.rng.calls, calls)
        self.assertEqual(self.data["hint"], snapshot["hint"])
        self.assert_public_invariants()

    def test_valid_aliases_are_accepted_by_advance(self):
        for field in ("action", "type", "op"):
            with self.subTest(field=field):
                game = MinesweeperGame(clock=FakeClock(100.0))
                rng = ProbeRng(seed=7)
                data = game.start({}, rng)
                move = {"index": 40, field: "reveal"}
                turn = game.advance(data, move, rng)
                self.assertEqual(rng.calls, 1)
                self.assertTrue(data["placed"])
                self.assertTrue(data["revealed"][40])
                self.assertFalse(turn.finished)

    def test_advance_never_raises_on_hostile_types(self):
        for bad in (None, 0, [], {}, object()):
            data = self.game.start({}, ProbeRng(seed=1))
            turn = self.game.advance(data, bad, ExplodingRng())
            self.assertIsInstance(turn, Turn)
            self.assertIsNone(data["mine_cells"])


class LifecycleTests(MinesweeperTestCase):
    def test_restart_resets_state_and_ignores_previous_view(self):
        self.reveal(40)
        self.flag(0)
        self.game.hint(self.data)
        previous = self.game.public(self.data)
        fresh_state = self.game.start({}, ExplodingRng())
        for garbage in (None, previous, "previous", 42, {"mine_cells": MINE_WALL, "best": 3}):
            with self.subTest(previous=repr(garbage)):
                rng = ExplodingRng()
                fresh = self.game.restart({}, rng, garbage)
                self.assertEqual(rng.calls, 0)
                self.assertEqual(fresh, fresh_state)
                self.assertEqual(set(fresh), STATE_KEYS)
                self.assertEqual(fresh["status"], "ready")
                self.assertIsNone(fresh["mine_cells"])
                self.assertFalse(fresh["placed"])
                self.assertEqual(fresh["revealed"], [False] * CELL_COUNT)
                self.assertEqual(fresh["flagged"], [False] * CELL_COUNT)
                self.assertEqual(fresh["event_seq"], 0)
                self.assertIsNone(fresh["hint"])
                self.assertIsNone(fresh["started_at"])
                self.assertIsNone(fresh["ended_at"])
                self.assert_public_invariants(fresh)

    def test_restart_after_loss_or_win_is_clean_and_playable(self):
        for layout, first in ((MINE_WALL, 80), (MINE_TOP, 40)):
            data, rng, turn = self.layout_data(layout, first=first)
            if not turn.finished:
                mine = next(index for index in data["mine_cells"] if not data["revealed"][index])
                self.reveal(mine, data=data, rng=rng)
            self.assertIn(data["status"], ("won", "lost"))
            fresh = self.game.restart({}, ProbeRng(seed=31), self.game.public(data))
            self.assertEqual(fresh["status"], "ready")
            again_rng = ProbeRng(seed=32)
            turn = self.game.advance(fresh, payload("reveal", 40), again_rng)
            self.assertFalse(turn.finished)
            self.assertEqual(again_rng.calls, 1)
            self.assert_public_invariants(fresh)

    def test_concede_before_first_reveal(self):
        snapshot = copy.deepcopy(self.data)
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(self.data["status"], "stopped")
        self.assertIsNone(self.data["started_at"])
        self.assertIsNone(self.data["ended_at"])
        self.assertIsNone(self.data["hint"])
        self.assertEqual(self.data["last_event"]["type"], "stopped")
        self.assertEqual(self.rng.calls, 0)
        view = self.assert_public_invariants()
        self.assertTrue(view["finished"])
        self.assertFalse(view["ended"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["started"])
        # A second concede is idempotent, and any move is a no-op.
        stopped = copy.deepcopy(self.data)
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(self.data, stopped)
        for action, index in (("reveal", 40), ("flag", 0), ("chord", 40)):
            self.move(action, index)
            self.assertEqual(self.data, stopped)
        self.assertEqual(self.rng.calls, 0)

    def test_concede_in_progress_freezes_clock_and_keeps_mines_hidden(self):
        self.reveal(40)
        self.flag(0)
        self.game.hint(self.data)
        self.clock.advance(12.4)
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(self.data["status"], "stopped")
        self.assertEqual(self.data["ended_at"], 112.4)
        self.assertIsNone(self.data["hint"])
        self.assertEqual(self.data["last_event"]["type"], "stopped")
        self.assertTrue(self.data["flagged"][0])
        self.assertIn("用时 12 秒", turn.facts)
        view = self.assert_public_invariants()
        self.assertEqual(view["elapsed"], 12)
        self.assertTrue(view["finished"])
        self.assertFalse(view["ended"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertNotIn("all_mines", view)
        self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
        stopped = copy.deepcopy(self.data)
        self.clock.advance(500)
        view = self.assert_public_invariants()
        self.assertEqual(view["elapsed"], 12)
        for action, index in (("reveal", 1), ("flag", 1), ("chord", 40)):
            self.move(action, index)
            self.assertEqual(self.data, stopped)
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(self.data, stopped)
        self.assertEqual(self.rng.calls, 1)

    def test_concede_does_not_override_a_recorded_result(self):
        # Loss first.
        lost = self.game.start({}, self.rng)
        self.game.advance(lost, payload("reveal", 40), self.rng)
        mine = next(index for index in lost["mine_cells"] if not lost["revealed"][index])
        self.game.advance(lost, payload("reveal", mine), self.rng)
        snapshot = copy.deepcopy(lost)
        turn = self.game.concede(lost)
        self.assertEqual(lost, snapshot)
        self.assertEqual(lost["status"], "lost")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        # Win next.
        won, rng, _ = self.layout_data(MINE_TOP, first=40)
        snapshot = copy.deepcopy(won)
        turn = self.game.concede(won)
        self.assertEqual(won, snapshot)
        self.assertEqual(won["status"], "won")
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")

    def test_clock_starts_on_first_reveal_and_follows_server_time(self):
        self.assertEqual(self.game.public(self.data)["elapsed"], 0)
        self.clock.advance(50)
        self.flag(8)
        view = self.assert_public_invariants()
        self.assertFalse(view["started"])
        self.assertIsNone(view["started_at"])
        self.assertEqual(view["elapsed"], 0)
        self.clock.advance(30)  # now 180
        self.reveal(40)
        view = self.assert_public_invariants()
        self.assertTrue(view["started"])
        self.assertEqual(view["started_at"], 180.0)
        self.assertEqual(view["elapsed"], 0)
        self.clock.advance(12.9)
        self.assertEqual(self.assert_public_invariants()["elapsed"], 12)
        self.clock.advance(0.1)
        self.assertEqual(self.assert_public_invariants()["elapsed"], 13)
        # Finish the round; elapsed freezes at the server ended_at time.
        # Release the temporary flag first so every safe cell can be cleared.
        if self.data["flagged"][8]:
            self.assertFalse(self.flag(8).finished)
        self.clock.advance(2.7)
        for index in self.uncovered_safe(self.data):
            turn = self.reveal(index)
            if turn.finished:
                break
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(self.data["ended_at"], 195.7)
        self.assertEqual(self.assert_public_invariants()["elapsed"], 15)
        self.clock.advance(500)
        view = self.assert_public_invariants()
        self.assertEqual(view["elapsed"], 15)
        self.assertEqual(view["started_at"], 180.0)

    def test_clock_freezes_on_a_loss(self):
        self.reveal(40)
        self.clock.advance(11.2)
        mine = next(index for index in self.data["mine_cells"] if not self.data["revealed"][index])
        turn = self.reveal(mine)
        self.assertTrue(turn.finished)
        self.assertEqual(self.data["ended_at"], 111.2)
        view = self.assert_public_invariants()
        self.assertEqual(view["elapsed"], 11)
        self.clock.advance(400)
        self.assertEqual(self.assert_public_invariants()["elapsed"], 11)
        self.assertIn("用时 11 秒", turn.facts)

    def test_state_survives_json_round_trip_midgame(self):
        self.reveal(40)
        self.flag(8)
        restored = json.loads(json.dumps(self.data, ensure_ascii=False, allow_nan=False))
        self.assertEqual(restored, self.data)
        self.assertEqual(self.game.public(restored), self.game.public(self.data))
        target = next(index for index in self.uncovered_safe(restored) if index != 40)
        turn = self.reveal(target, data=restored)
        self.assertFalse(turn.finished)
        self.assertEqual(restored["event_seq"], self.data["event_seq"] + 1)
        self.assert_public_invariants(restored)
        # A hint and a flag also survive a round trip.
        self.game.hint(restored)
        restored = json.loads(json.dumps(restored, ensure_ascii=False, allow_nan=False))
        self.assert_public_invariants(restored)
        hint = restored["hint"]
        self.assertIsNotNone(hint)
        turn = self.reveal(hint, data=restored)
        self.assertIsNone(restored["hint"])
        self.assert_public_invariants(restored)

    def test_ended_state_survives_json_round_trip(self):
        data, rng, _ = self.layout_data(MINE_WALL, first=80)
        self.reveal(30, data=data, rng=rng)
        restored = json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))
        self.assertEqual(restored, data)
        self.assertEqual(self.game.public(restored), self.game.public(data))
        self.assert_public_invariants(restored)
        self.assertEqual(restored["mine_cells"], sorted(MINE_WALL))


class TextAndSceneTests(MinesweeperTestCase):
    def test_describe_action_variants_without_mutating_state(self):
        self.assertEqual(self.game.describe_action(self.data, payload("reveal", 40)), "翻开第 5 行第 5 列")
        self.assertEqual(self.game.describe_action(self.data, payload("flag", 0)), "在第 1 行第 1 列插上一面小旗")
        self.assertEqual(self.game.describe_action(self.data, payload("chord", 40)), "对第 5 行第 5 列的数字执行和值展开")
        self.assertIn("无效", self.game.describe_action(self.data, "not json"))
        self.assertIn("无效", self.game.describe_action(self.data, '{"action":"reveal","index":81}'))
        self.assertEqual(self.game.describe_action(None, payload("reveal", 80)), "翻开第 9 行第 9 列")

        self.reveal(40)
        self.flag(0)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        self.assertEqual(self.game.describe_action(self.data, payload("flag", 0)), "取下第 1 行第 1 列的小旗")
        self.assertIn("小旗", self.game.describe_action(self.data, payload("reveal", 0)))
        self.assertIn("已经翻开", self.game.describe_action(self.data, payload("reveal", 40)))
        self.assertIn("已翻开", self.game.describe_action(self.data, payload("flag", 40)))
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)

    def test_scene_details_for_ready_and_playing_views(self):
        ready = self.game.scene_details(self.game.public(self.data))
        self.assertEqual(ready["progress"], f"0/{SAFE_TOTAL}")
        self.assertEqual(ready["revealed_count"], 0)
        self.assertEqual(ready["safe_total"], SAFE_TOTAL)
        self.assertEqual(ready["mines"], MINES)
        self.assertEqual(ready["flags_used"], 0)
        self.assertEqual(ready["flags_left"], MINES)
        self.assertEqual(ready["moves"], 0)
        self.assertEqual(ready["elapsed"], 0)
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["outcome"], "")
        self.assertEqual(ready["last_action"], "尚未开始")
        self.assertEqual(ready["hint"], "")
        self.assertIn("尚未翻开第一格", ready["summary"])
        json.dumps(ready, ensure_ascii=False, allow_nan=False)

        self.reveal(40)
        self.flag(0)
        playing = self.game.scene_details(self.game.public(self.data))
        view = self.game.public(self.data)
        self.assertEqual(playing["progress"], f"{view['revealed_count']}/{SAFE_TOTAL}")
        self.assertEqual(playing["revealed_count"], view["revealed_count"])
        self.assertEqual(playing["flags_used"], 1)
        self.assertEqual(playing["flags_left"], MINES - 1)
        self.assertEqual(playing["status"], "playing")
        self.assertIn("已排查", playing["summary"])
        self.assertIn(f"已插旗 1/{MINES}", playing["summary"])
        self.assertIn("剩余雷数", playing["summary"])
        self.assertIn("最近动作", playing["summary"])
        self.assertIn("插上一面小旗", playing["last_action"])
        self.assertEqual(playing["moves"], self.data["moves"])
        self.assertEqual(playing["elapsed"], 0)

        self.game.hint(self.data)
        hinted = self.game.scene_details(self.game.public(self.data))
        hint = self.data["hint"]
        self.assertIn(position(hint), hinted["hint"])
        self.assertIn("是安全的", hinted["hint"])
        self.assertIn("提示", hinted["summary"])
        self.assertEqual(hinted["last_action"], f"提示{position(hint)}是安全的")

    def test_scene_details_for_win_loss_and_stop(self):
        won, rng, _ = self.layout_data(MINE_TOP, first=40)
        won_details = self.game.scene_details(self.game.public(won))
        self.assertEqual(won_details["progress"], f"{SAFE_TOTAL}/{SAFE_TOTAL}")
        self.assertEqual(won_details["status"], "won")
        self.assertEqual(won_details["outcome"], "puzzle_win")
        self.assertIn("清场成功", won_details["summary"])
        self.assertIn("清场成功", won_details["last_action"])
        self.assertEqual(won_details["flags_used"], MINES)
        self.assertEqual(won_details["flags_left"], 0)

        lost, rng, _ = self.layout_data(MINE_WALL, first=80)
        self.reveal(30, data=lost, rng=rng)
        lost_details = self.game.scene_details(self.game.public(lost))
        self.assertEqual(lost_details["status"], "lost")
        self.assertEqual(lost_details["outcome"], "puzzle_over")
        self.assertIn("踩雷结束", lost_details["summary"])
        self.assertIn("踩到", lost_details["last_action"])
        self.assertIn(position(30), lost_details["last_action"])
        self.assertIn("用时", lost_details["summary"])

        stopped, rng, _ = self.layout_data(MINE_WALL, first=80)
        self.flag(0, data=stopped, rng=rng)
        self.game.concede(stopped)
        stopped_details = self.game.scene_details(self.game.public(stopped))
        self.assertEqual(stopped_details["status"], "stopped")
        self.assertEqual(stopped_details["outcome"], "stopped")
        self.assertIn("已主动结束本局", stopped_details["summary"])
        self.assertEqual(stopped_details["last_action"], "主动结束了本局")
        self.assertEqual(stopped_details["flags_used"], 1)

    def test_scene_details_handles_missing_and_garbage_views(self):
        self.assertIsNone(self.game.scene_details(None))
        self.assertIsNone(self.game.scene_details("view"))
        self.assertIsNone(self.game.scene_details([]))

        empty = self.game.scene_details({})
        self.assertEqual(empty["progress"], f"0/{SAFE_TOTAL}")
        self.assertEqual(empty["safe_total"], SAFE_TOTAL)
        self.assertEqual(empty["mines"], MINES)
        self.assertEqual(empty["flags_left"], MINES)
        self.assertEqual(empty["status"], "unknown")
        self.assertEqual(empty["outcome"], "")
        self.assertEqual(empty["last_action"], "")
        self.assertEqual(empty["hint"], "")
        json.dumps(empty, ensure_ascii=False, allow_nan=False)

        garbage = self.game.scene_details({
            "revealed_count": "many", "safe_total": -5, "mines": "x",
            "flags_left": None, "flags_used": 99, "moves": -3, "elapsed": "soon",
            "status": 5, "outcome": ["?"], "last_event": "bad", "hint": 999,
            "grid": "nope",
        })
        self.assertEqual(garbage["progress"], f"0/{SAFE_TOTAL}")
        self.assertEqual(garbage["safe_total"], SAFE_TOTAL)
        self.assertEqual(garbage["mines"], MINES)
        self.assertGreaterEqual(garbage["flags_used"], 0)
        self.assertLessEqual(garbage["flags_used"], MINES)
        self.assertGreaterEqual(garbage["flags_left"], 0)
        self.assertLessEqual(garbage["flags_left"], MINES)
        self.assertEqual(garbage["status"], "unknown")
        self.assertEqual(garbage["outcome"], "")
        self.assertEqual(garbage["last_action"], "")
        self.assertEqual(garbage["hint"], "")
        json.dumps(garbage, ensure_ascii=False, allow_nan=False)

        over = self.game.scene_details({"revealed_count": 999, "safe_total": 71, "flags_used": -2, "flags_left": 99})
        self.assertEqual(over["revealed_count"], SAFE_TOTAL)
        self.assertLessEqual(over["flags_used"], MINES)
        self.assertLessEqual(over["flags_left"], MINES)

    def test_scene_details_only_reads_the_public_view(self):
        self.reveal(40)
        view = self.game.public(self.data)
        expected = self.game.scene_details(view)
        copied = json.loads(json.dumps(view, ensure_ascii=False))
        self.assertEqual(self.game.scene_details(copied), expected)
        self.assertNotIn("mine_cells", json.dumps(expected, ensure_ascii=False))
        self.assertNotIn("mine_cells", json.dumps(copied, ensure_ascii=False))


class DifficultyCatalogTests(unittest.TestCase):
    def test_three_levels_share_a_9x9_board(self):
        self.assertEqual(DIFFICULTY_ORDER, ("easy", "standard", "expert"))
        self.assertEqual(DEFAULT_DIFFICULTY, "standard")
        self.assertEqual(
            [DIFFICULTIES[key]["name"] for key in DIFFICULTY_ORDER],
            ["轻松", "标准", "挑战"],
        )
        self.assertEqual([mines_for(key) for key in DIFFICULTY_ORDER], [8, 10, 13])
        self.assertEqual([safe_total_for(key) for key in DIFFICULTY_ORDER], [73, 71, 68])
        self.assertEqual(mines_for("standard"), MINES)
        self.assertEqual(safe_total_for("standard"), SAFE_TOTAL)
        self.assertEqual((ROWS, COLS, CELL_COUNT), (9, 9, 81))
        for key in DIFFICULTY_ORDER:
            self.assertEqual(DIFFICULTIES[key]["id"], key)
            self.assertEqual(difficulty_name(key), LEVEL_NAMES[key])
            self.assertEqual(safe_total_for(key), CELL_COUNT - LEVEL_MINES[key])
        # Unknown, missing or hostile values fall back to the standard board.
        for value in (None, "", "nightmare", "EASY", 8, 8.0, True, ["easy"], {"id": "easy"}):
            with self.subTest(value=repr(value)):
                self.assertEqual(mines_for(value), MINES)
                self.assertEqual(safe_total_for(value), SAFE_TOTAL)
                self.assertEqual(difficulty_name(value), "标准")
        self.assertEqual(mines_for(), MINES)
        self.assertEqual(difficulty_name(), "标准")

    def test_largest_mine_count_fits_outside_every_first_click_safe_zone(self):
        worst_zone = max(len(zone) for zone in SAFE_ZONES)
        self.assertEqual(worst_zone, 9)
        self.assertEqual(CELL_COUNT - worst_zone, 72)
        self.assertLessEqual(max(LEVEL_MINES.values()), CELL_COUNT - worst_zone)
        for difficulty in DIFFICULTY_ORDER:
            for index in range(CELL_COUNT):
                usable = CELL_COUNT - len(SAFE_ZONES[index])
                self.assertLessEqual(mines_for(difficulty), usable, (difficulty, index))


class DifficultySelectTests(MinesweeperTestCase):
    def assert_clean_ready(self, data, difficulty):
        self.assertEqual(data["difficulty"], difficulty)
        self.assertEqual(data["mines"], LEVEL_MINES[difficulty])
        self.assertEqual(data["mine_cells"], None)
        self.assertFalse(data["placed"])
        self.assertEqual(data["revealed"], [False] * CELL_COUNT)
        self.assertEqual(data["flagged"], [False] * CELL_COUNT)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["event_seq"], 0)
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
        self.assertIsNone(data["hint"])
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["ended_at"])
        self.assertFalse(data["new_best"])
        view = self.assert_public_invariants(data)
        self.assertEqual(view["difficulty"], difficulty)
        self.assertEqual(view["difficulty_name"], LEVEL_NAMES[difficulty])
        self.assertEqual(view["mines"], LEVEL_MINES[difficulty])
        self.assertEqual(view["safe_total"], CELL_COUNT - LEVEL_MINES[difficulty])
        self.assertEqual(view["flags_used"], 0)
        self.assertEqual(view["flags_left"], LEVEL_MINES[difficulty])
        self.assertEqual(view["revealed_count"], 0)
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["status"], "ready")
        self.assertFalse(view["started"])
        self.assertIsNone(view["started_at"])
        self.assertIsNone(view["hint"])
        self.assertNotIn("all_mines", view)
        self.assertIs(view["new_best"], False)
        self.assertTrue(all(cell["revealed"] is False for cell in view["grid"]))
        self.assertTrue(all(cell["flag"] is False for cell in view["grid"]))
        return view

    def test_ready_switch_resets_board_without_rng_clock_or_moves(self):
        rng = ExplodingRng()
        self.assertEqual(self.rng.calls, 0)
        for target in ("easy", "expert", "standard"):
            with self.subTest(target=target):
                self.flag(0)
                self.flag(80)
                self.assertEqual(self.data["moves"], 2)
                self.assertEqual(self.data["event_seq"], 2)
                self.clock.advance(30)
                frozen = self.clock.now
                best_before = copy.deepcopy(self.data["best_times"])
                turn = self.game.advance(self.data, level_payload(target), rng)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertEqual(turn.outcome, "")
                self.assertIn("已切换", turn.facts)
                self.assertIn(LEVEL_NAMES[target], turn.facts)
                self.assertEqual(rng.calls, 0)
                self.assertEqual(self.rng.calls, 0)
                self.assertEqual(self.clock.now, frozen)
                self.assertEqual(self.data["best_times"], best_before)
                self.assert_clean_ready(self.data, target)

    def test_ready_switch_clears_pre_game_flags_and_hint_count(self):
        self.flag(0)
        self.flag(80)
        self.flag(1)
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_used"], 3)
        self.assertEqual(view["flags_left"], MINES - 3)
        self.assertEqual(view["moves"], 3)
        turn = self.level("easy")
        self.assertFalse(turn.finished)
        self.assertIn("轻松", turn.facts)
        self.assertIn("8", turn.facts)
        self.assert_clean_ready(self.data, "easy")
        self.assertEqual(self.rng.calls, 0)
        # After the switch a fresh flag is allowed and counted against 8, not 10.
        self.flag(0)
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_used"], 1)
        self.assertEqual(view["flags_left"], 7)

    def test_switching_to_the_current_difficulty_is_a_noop(self):
        self.flag(0)
        self.flag(80)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        turn = self.game.advance(self.data, level_payload("standard"), ExplodingRng())
        self.assertFalse(turn.finished)
        self.assertIn("已经是", turn.facts)
        self.assertIn("标准", turn.facts)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)
        self.assertEqual(self.data["moves"], 2)
        # The same rule holds for a non-default level.
        self.level("expert")
        self.flag(5)
        snapshot = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, level_payload("expert"), ExplodingRng())
        self.assertFalse(turn.finished)
        self.assertIn("已经是", turn.facts)
        self.assertIn("挑战", turn.facts)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.data["flagged"][5], True)
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.rng.calls, calls)

    def test_level_switches_preserve_existing_best_times(self):
        self.data["best_times"] = {"easy": 12, "standard": 19, "expert": 48}
        for target, expected_best in (("expert", 48), ("easy", 12), ("standard", 19)):
            with self.subTest(target=target):
                turn = self.game.advance(self.data, level_payload(target), ExplodingRng())
                self.assertIn("已切换", turn.facts)
                self.assert_clean_ready(self.data, target)
                self.assertEqual(
                    self.data["best_times"],
                    {"easy": 12, "standard": 19, "expert": 48},
                )
                view = self.assert_public_invariants()
                self.assertEqual(view["best_time"], expected_best)
                self.assertEqual(
                    [entry["best_time"] for entry in view["difficulties"]],
                    [12, 19, 48],
                )
                self.assertIsNone(view["hint"])
                self.assertFalse(view["started"])
        self.assertEqual(self.rng.calls, 0)

    def test_invalid_level_payloads_leave_ready_state_untouched(self):
        self.flag(0)
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        for bad in BAD_LEVEL_PAYLOADS:
            with self.subTest(bad=repr(bad)):
                turn = self.game.advance(self.data, bad, self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertEqual(self.data, snapshot)
                self.assertEqual(self.rng.calls, calls)
        self.assertEqual(self.data["difficulty"], "standard")
        self.assertEqual(self.rng.calls, 0)
        self.assert_public_invariants()

    def test_first_reveal_locks_the_difficulty_for_every_level(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                rng = ProbeRng(seed=900)
                data = self.game.start({}, rng)
                self.use_level(difficulty, data=data, rng=rng)
                turn = self.reveal(40, data=data, rng=rng)
                self.assertFalse(turn.finished)
                self.assertIn("首击安全", turn.facts)
                self.assertEqual(data["difficulty"], difficulty)
                self.assertEqual(rng.calls, 1)
                snapshot = copy.deepcopy(data)
                for target in DIFFICULTY_ORDER:
                    switch = self.game.advance(data, level_payload(target), rng)
                    self.assertIsInstance(switch, Turn)
                    self.assertFalse(switch.finished)
                    self.assertIn("锁定", switch.facts)
                    self.assertEqual(data, snapshot)
                    self.assertEqual(rng.calls, 1)
                view = self.assert_public_invariants(data)
                self.assertEqual(view["difficulty"], difficulty)
                self.assertEqual(view["mines"], LEVEL_MINES[difficulty])
                self.assertEqual(view["moves"], 1)
                self.assertTrue(view["started"])
                self.assertEqual(
                    self.game.describe_action(data, level_payload("easy")),
                    "尝试在难度锁定后切换难度（没有生效）",
                )

    def test_locked_switch_is_rejected_after_win_loss_and_stop(self):
        # Playing after a flag only is still unlocked; a real reveal locks it.
        self.flag(0)
        self.assertFalse(self.level("expert").finished)
        self.assertEqual(self.data["difficulty"], "expert")
        self.flag(0)
        self.reveal(40)
        snapshot = copy.deepcopy(self.data)
        turn = self.level("easy")
        self.assertIn("锁定", turn.facts)
        self.assertEqual(self.data, snapshot)

        # Won.
        won, rng, _ = self.layout_data(MINE_TOP, first=40)
        snapshot = copy.deepcopy(won)
        turn = self.game.advance(won, level_payload("easy"), self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(won, snapshot)
        self.assert_public_invariants(won)

        # Lost.
        lost = self.game.start({}, self.rng)
        self.reveal(40, data=lost)
        mine = next(index for index in lost["mine_cells"] if not lost["revealed"][index])
        self.reveal(mine, data=lost)
        self.assertEqual(lost["status"], "lost")
        snapshot = copy.deepcopy(lost)
        turn = self.game.advance(lost, level_payload("expert"), self.rng)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(lost, snapshot)
        self.assert_public_invariants(lost)

        # Stopped after starting and stopped before the first reveal.
        for started in (True, False):
            stopped = self.game.start({}, self.rng)
            if started:
                self.reveal(40, data=stopped)
            self.game.concede(stopped)
            self.assertEqual(stopped["status"], "stopped")
            snapshot = copy.deepcopy(stopped)
            turn = self.game.advance(stopped, level_payload("easy"), self.rng)
            self.assertFalse(turn.finished)
            self.assertIn("锁定", turn.facts)
            self.assertEqual(stopped, snapshot)
            self.assert_public_invariants(stopped)

    def test_flagging_still_works_before_first_reveal_after_a_switch(self):
        self.level("easy")
        self.flag(0)
        self.flag(80)
        view = self.assert_public_invariants()
        self.assertEqual(view["flags_used"], 2)
        self.assertEqual(view["flags_left"], 6)
        self.assertFalse(view["started"])
        self.assertEqual(view["status"], "ready")
        self.assertEqual(self.rng.calls, 0)
        # First reveal keeps the pre-game flags and locks the easy board.
        turn = self.reveal(40)
        self.assertFalse(turn.finished)
        self.assertEqual(self.rng.calls, 1)
        view = self.assert_public_invariants()
        self.assertTrue(view["started"])
        self.assertEqual(view["difficulty"], "easy")
        self.assertEqual(view["flags_used"], 2)
        self.assertEqual(view["flags_left"], 6)
        self.assertEqual(view["moves"], 3)


class DifficultyPlayTests(MinesweeperTestCase):
    def test_every_first_click_is_safe_for_every_difficulty(self):
        for difficulty in DIFFICULTY_ORDER:
            for index in range(CELL_COUNT):
                with self.subTest(difficulty=difficulty, index=index):
                    clock = FakeClock(250.0)
                    game = MinesweeperGame(clock=clock)
                    rng = ProbeRng(seed=700 + index)
                    data = game.start({}, rng)
                    if difficulty != DEFAULT_DIFFICULTY:
                        switch = game.advance(data, level_payload(difficulty), rng)
                        self.assertIn("已切换", switch.facts)
                    self.assertEqual(rng.calls, 0)
                    mines = LEVEL_MINES[difficulty]
                    safe_total = CELL_COUNT - mines
                    turn = game.advance(data, payload("reveal", index), rng)
                    self.assertEqual(rng.calls, 1)
                    self.assertTrue(data["placed"])
                    self.assertEqual(data["difficulty"], difficulty)
                    self.assertEqual(data["mines"], mines)
                    self.assertEqual(data["started_at"], 250.0)
                    self.assertEqual(data["status"], "playing" if not turn.finished else "won")
                    mine_set = set(data["mine_cells"])
                    self.assertEqual(len(data["mine_cells"]), mines)
                    self.assertEqual(len(mine_set), mines)
                    self.assertTrue(mine_set.isdisjoint(SAFE_ZONES[index]))
                    self.assertTrue(data["revealed"][index])
                    for neighbor in NEIGHBORS[index]:
                        self.assertNotIn(neighbor, mine_set)
                        self.assertTrue(data["revealed"][neighbor])
                    view = game.public(data)
                    self.assertEqual(view["difficulty"], difficulty)
                    self.assertEqual(view["mines"], mines)
                    self.assertEqual(view["safe_total"], safe_total)
                    self.assertEqual(view["flags_left"], mines)
                    self.assertEqual(view["flags_used"], 0)
                    self.assertEqual(view["grid"][index]["count"], 0)
                    self.assertFalse(view["ended"])
                    self.assertNotIn("all_mines", view)
                    self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
                    if turn.finished:
                        self.assertEqual(turn.outcome, "puzzle_win")
                        self.assertEqual(data["status"], "won")
                        self.assertEqual(view["revealed_count"], safe_total)
                        self.assertEqual(data["moves"], 1)
                    else:
                        self.assertEqual(turn.outcome, "")
                        self.assertEqual(data["last_event"]["seq"], 1)
                        self.assertEqual(data["last_event"]["type"], "reveal")
                        self.assertEqual(data["last_event"]["index"], index)
                        self.assertTrue(data["last_event"].get("first"))

    def test_flag_limit_equals_the_actual_mine_count_for_each_level(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                game = MinesweeperGame(clock=FakeClock(100.0))
                rng = ProbeRng(seed=31)
                data = game.start({}, rng)
                if difficulty != DEFAULT_DIFFICULTY:
                    game.advance(data, level_payload(difficulty), rng)
                mines = LEVEL_MINES[difficulty]
                for index in range(mines):
                    turn = game.advance(data, payload("flag", index), rng)
                    self.assertFalse(turn.finished)
                view = game.public(data)
                self.assertEqual(view["difficulty"], difficulty)
                self.assertEqual(view["flags_used"], mines)
                self.assertEqual(view["flags_left"], 0)
                self.assertIn(f"{mines}/{mines}", turn.facts)
                self.assertEqual(view["safe_total"], CELL_COUNT - mines)
                snapshot = copy.deepcopy(data)
                turn = game.advance(data, payload("flag", mines), rng)
                self.assertEqual(data, snapshot)
                self.assertIn("用完", turn.facts)
                self.assertIn(f"{mines}/{mines}", turn.facts)
                self.assertEqual(rng.calls, 0)
                self.assertEqual(game.public(data)["flags_left"], 0)
                # Removing a flag works and costs no mine placement either.
                turn = game.advance(data, payload("flag", 0), rng)
                self.assertFalse(data["flagged"][0])
                self.assertEqual(game.public(data)["flags_left"], 1)
                self.assertEqual(rng.calls, 0)

    def test_hint_win_threshold_and_best_time_follow_the_chosen_level(self):
        for difficulty, layout in LEVEL_WALLS.items():
            with self.subTest(difficulty=difficulty):
                self.clock.now = 100.0
                data, rng, first_turn = self.layout_data(layout, first=80, difficulty=difficulty)
                self.assertFalse(first_turn.finished)
                self.assertIn("首击安全", first_turn.facts)
                mines = len(layout)
                self.assertEqual(mines, LEVEL_MINES[difficulty])
                safe_total = CELL_COUNT - mines
                self.assertEqual(data["mine_cells"], sorted(layout))
                self.assertEqual(data["difficulty"], difficulty)
                self.assertEqual(rng.calls, 1)
                self.assertEqual(self.clock.now, 100.0)
                self.game.hint(data)
                hint = data["hint"]
                self.assertIsNotNone(hint)
                self.assertFalse(data["revealed"][hint])
                self.assertFalse(data["flagged"][hint])
                self.assertNotIn(hint, data["mine_cells"])
                view = self.game.public(data)
                self.assertEqual(view["hint"], hint)
                self.assertEqual(view["safe_total"], safe_total)
                self.assertEqual(view["mines"], mines)
                self.assertNotIn("all_mines", view)
                self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
                self.assertFalse(data["revealed"][0])
                self.assertNotIn(0, data["mine_cells"])
                self.assertEqual(self.game._mine_counts(data["mine_cells"])[0], 2)
                for index in range(1, CELL_COUNT):
                    if index in data["mine_cells"] or data["revealed"][index]:
                        continue
                    turn = self.game.advance(data, payload("reveal", index), rng)
                    self.assertFalse(turn.finished, index)
                self.assertIsNone(data["hint"])  # a successful reveal clears it
                self.assertFalse(data["revealed"][0])
                self.assertEqual(sum(1 for value in data["revealed"] if value), safe_total - 1)
                self.assertEqual(data["status"], "playing")
                # One safe cell short is not a win for this difficulty.
                self.assertEqual(self.game.public(data)["revealed_count"], safe_total - 1)
                self.assertFalse(self.game.public(data)["ended"])
                self.assertEqual(data["best_times"], NO_BEST)
                self.assertEqual(self.game.public(data)["best_time"], None)
                self.clock.advance(19.7)
                turn = self.game.advance(data, payload("reveal", 0), rng)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "puzzle_win")
                self.assertEqual(rng.calls, 1)
                view = self.game.public(data)
                self.assertEqual(view["status"], "won")
                self.assertEqual(view["revealed_count"], safe_total)
                self.assertEqual(view["flags_used"], mines)
                self.assertEqual(view["flags_left"], 0)
                self.assertEqual(view["elapsed"], 19)
                self.assertEqual(view["best_time"], 19)
                self.assertEqual(view["best_times"], {**NO_BEST, difficulty: 19})
                self.assertIs(view["new_best"], True)
                self.assertIs(view["last_event"]["new_best"], True)
                self.assertIn("刷新", turn.facts)
                self.assertIn(LEVEL_NAMES[difficulty], turn.facts)
                self.assert_public_invariants(data)

    def test_public_projection_never_leaks_mines_while_playing_any_level(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                rng = ProbeRng(seed=77)
                data = self.game.start({}, rng)
                self.use_level(difficulty, data=data, rng=rng)
                self.reveal(40, data=data, rng=rng)
                flag_index = next(index for index in range(CELL_COUNT) if not data["revealed"][index])
                self.flag(flag_index, data=data, rng=rng)
                self.game.hint(data)
                view = self.assert_public_invariants(data)
                self.assertFalse(view["ended"])
                self.assertNotIn("all_mines", view)
                self.assertTrue(all(cell["mine"] is None for cell in view["grid"]))
                self.assertEqual(view["mines"], LEVEL_MINES[difficulty])
                self.assertEqual(view["safe_total"], CELL_COUNT - LEVEL_MINES[difficulty])
                self.assertLessEqual(view["flags_left"], LEVEL_MINES[difficulty])
                serialized = json.dumps(view, ensure_ascii=False)
                for forbidden in ("mine_cells", "placed", "event_seq", "hint_count", "ended_at", "all_mines"):
                    self.assertNotIn(forbidden, serialized)

    def test_difficulty_state_survives_json_round_trip(self):
        self.use_level("expert")
        self.reveal(40)
        self.flag(self.data["mine_cells"][0])
        restored = json.loads(json.dumps(self.data, ensure_ascii=False, allow_nan=False))
        self.assertEqual(restored, self.data)
        self.assertEqual(self.game.public(restored), self.game.public(self.data))
        self.assert_public_invariants(restored)
        self.clock.advance(18)
        turn = self.finish_win(restored, self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        restored = json.loads(json.dumps(restored, ensure_ascii=False, allow_nan=False))
        self.assert_public_invariants(restored)
        view = self.game.public(restored)
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["mines"], 13)
        self.assertEqual(view["best_time"], 18)
        self.assertIs(view["new_best"], True)
        # JSON string keys stay difficulty ids after the round trip.
        self.assertEqual(restored["best_times"], {"easy": None, "standard": None, "expert": 18})


class BestTimeTests(MinesweeperTestCase):
    def test_only_a_completed_win_writes_a_record(self):
        self.assertEqual(self.data["best_times"], NO_BEST)
        self.assert_public_invariants()
        # In progress, flagged-only, lost and stopped rounds never write a record.
        self.flag(0)
        self.assertEqual(self.data["best_times"], NO_BEST)
        self.reveal(40)
        self.clock.advance(30)
        self.assertEqual(self.data["best_times"], NO_BEST)
        self.assertIsNone(self.game.public(self.data)["best_time"])
        mine = next(index for index in self.data["mine_cells"]
                    if not self.data["revealed"][index] and not self.data["flagged"][index])
        turn = self.reveal(mine)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(self.data["status"], "lost")
        self.assertEqual(self.data["best_times"], NO_BEST)
        self.assertEqual(self.assert_public_invariants()["best_times"], NO_BEST)
        self.assertIs(self.assert_public_invariants()["new_best"], False)
        self.assertNotIn("new_best", self.assert_public_invariants()["last_event"])
        self.assertNotIn("刷新", turn.facts)
        self.assertNotIn("最佳用时", turn.facts)
        # Stopping mid-game after a long time is not a record either.
        stopped = self.game.start({}, self.rng)
        self.game.advance(stopped, payload("reveal", 40), self.rng)
        self.clock.advance(600)
        turn = self.game.concede(stopped)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(stopped["best_times"], NO_BEST)
        self.assertIs(self.game.public(stopped)["new_best"], False)
        self.assertIsNone(self.game.public(stopped)["best_time"])
        # A fresh round can still win and set the first record.
        game, data, rng, turn, clock = self.win_after("standard", 12)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["best_times"], {"easy": None, "standard": 12, "expert": None})
        self.assertEqual(data["status"], "won")
        self.assertTrue(data["new_best"])
        view = self.assert_public_invariants(data)
        self.assertEqual(view["best_time"], 12)
        self.assertEqual(view["best_times"], {"easy": None, "standard": 12, "expert": None})
        self.assertEqual([entry["best_time"] for entry in view["difficulties"]], [None, 12, None])
        self.assertIs(view["new_best"], True)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertIs(view["last_event"]["new_best"], True)
        self.assertEqual(view["elapsed"], 12)
        self.assertIn("清场成功", turn.facts)
        self.assertIn("刷新「标准」最佳用时：12 秒", turn.facts)
        self.assertIn("71", turn.facts)
        self.assertIn("再来一局", turn.facts)

    def test_slower_or_tied_wins_do_not_replace_the_record(self):
        # Existing standard record is 12 seconds.
        prior = {"easy": None, "standard": 12, "expert": None}
        for seconds, expected_new in ((15, False), (12, False), (8, True)):
            with self.subTest(seconds=seconds):
                game, data, rng, turn, clock = self.win_after(
                    "standard", seconds, seed=120 + seconds, best_times=prior,
                )
                view = game.public(data)
                self.assertEqual(view["elapsed"], seconds)
                self.assertEqual(view["best_time"], min(12, seconds))
                self.assertEqual(data["best_times"]["standard"], min(12, seconds))
                self.assertIs(data["new_best"], expected_new)
                self.assertIs(view["new_best"], expected_new)
                self.assertIs(view["last_event"]["new_best"], expected_new)
                if expected_new:
                    self.assertIn(f"刷新「标准」最佳用时：{seconds} 秒", turn.facts)
                else:
                    self.assertNotIn("刷新「标准」", turn.facts)
                    self.assertIn("没有刷新纪录", turn.facts)
                    self.assertIn("最佳用时仍是 12 秒", turn.facts)
                self.assertIn("清场成功", turn.facts)
                # Other difficulties are untouched.
                self.assertEqual(view["best_times"]["easy"], None)
                self.assertEqual(view["best_times"]["expert"], None)

    def test_records_are_independent_for_each_difficulty(self):
        _, easy_data, _, _, _ = self.win_after("easy", 20, seed=201)
        self.assertEqual(easy_data["best_times"], {"easy": 20, "standard": None, "expert": None})
        self.assertEqual(self.game.public(easy_data)["best_time"], 20)

        _, standard_data, _, _, _ = self.win_after(
            "standard", 9, seed=202,
            best_times={"easy": 20, "standard": None, "expert": None},
        )
        self.assertEqual(standard_data["best_times"], {"easy": 20, "standard": 9, "expert": None})
        self.assertEqual(self.game.public(standard_data)["best_time"], 9)
        self.assertIs(self.game.public(standard_data)["new_best"], True)

        _, expert_data, _, _, _ = self.win_after(
            "expert", 45, seed=203,
            best_times={"easy": 20, "standard": 9, "expert": None},
        )
        self.assertEqual(expert_data["best_times"], {"easy": 20, "standard": 9, "expert": 45})
        expert_view = self.game.public(expert_data)
        self.assertEqual(expert_view["difficulty"], "expert")
        self.assertEqual(expert_view["mines"], 13)
        self.assertEqual(expert_view["best_time"], 45)
        self.assertEqual(expert_view["last_event"]["type"], "win")
        self.assertIs(expert_view["last_event"]["new_best"], True)
        self.assertEqual(
            [entry["best_time"] for entry in expert_view["difficulties"]],
            [20, 9, 45],
        )
        # Easy was not touched by the standard and expert wins.
        self.assertEqual(self.game.public(expert_data)["best_times"]["easy"], 20)

        # A slower easy win keeps the old easy record while reporting the miss.
        _, slower_easy, _, slow_turn, _ = self.win_after(
            "easy", 25, seed=204,
            best_times={"easy": 20, "standard": 9, "expert": 45},
        )
        self.assertEqual(slower_easy["best_times"], {"easy": 20, "standard": 9, "expert": 45})
        slower_view = self.game.public(slower_easy)
        self.assertEqual(slower_view["best_time"], 20)
        self.assertIs(slower_view["new_best"], False)
        self.assertIn("最佳用时仍是 20 秒", slow_turn.facts)
        self.assertIn("没有刷新纪录", slow_turn.facts)

        # A faster expert win only replaces the expert record.
        _, faster_expert, _, fast_turn, _ = self.win_after(
            "expert", 30, seed=205,
            best_times={"easy": 20, "standard": 9, "expert": 45},
        )
        self.assertEqual(faster_expert["best_times"], {"easy": 20, "standard": 9, "expert": 30})
        self.assertIs(self.game.public(faster_expert)["new_best"], True)
        self.assertIn("刷新「挑战」最佳用时：30 秒", fast_turn.facts)
        self.assertNotIn("没有刷新纪录", fast_turn.facts)
        self.assertEqual(self.game.public(faster_expert)["best_time"], 30)

    def test_elapsed_uses_the_injected_clock_and_floors_to_whole_seconds(self):
        game, data, rng, turn, clock = self.win_after("expert", 17.9, seed=301, started=100.0)
        self.assertEqual(data["started_at"], 100.0)
        self.assertAlmostEqual(data["ended_at"], 117.9, places=6)
        self.assertEqual(clock.now, 117.9)
        view = game.public(data)
        self.assertEqual(view["elapsed"], 17)
        self.assertEqual(view["best_time"], 17)
        self.assertEqual(data["best_times"]["expert"], 17)
        self.assertIs(view["new_best"], True)
        self.assertIn("用时 17 秒", turn.facts)
        self.assertIn("刷新「挑战」最佳用时：17 秒", turn.facts)
        # The elapsed value freezes once the clock moves again.
        clock.advance(500)
        self.assertEqual(game.public(data)["elapsed"], 17)
        self.assertEqual(game.public(data)["best_time"], 17)

    def test_sub_second_wins_record_the_one_second_minimum(self):
        # A first-click clear (or any win under a test clock) has elapsed 0.
        data, rng, turn = self.layout_data(MINE_TOP, first=40)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        view = self.assert_public_invariants(data)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(data["best_times"]["standard"], 1)
        self.assertEqual(view["best_time"], 1)
        self.assertEqual(view["best_times"], {"easy": None, "standard": 1, "expert": None})
        self.assertIs(view["new_best"], True)
        self.assertIs(view["last_event"]["new_best"], True)
        self.assertIn("刷新「标准」最佳用时：1 秒", turn.facts)
        # A later 0-second win ties the 1-second record, so it is not a new best.
        game, data2, rng2, turn2, clock = self.win_after(
            "standard", 0.4, seed=302, started=100.0, best_times={"standard": 1},
        )
        self.assertEqual(game.public(data2)["elapsed"], 0)
        self.assertEqual(data2["best_times"]["standard"], 1)
        self.assertIs(game.public(data2)["new_best"], False)
        self.assertIn("没有刷新纪录", turn2.facts)
        self.assertIn("最佳用时仍是 1 秒", turn2.facts)

    def test_win_texts_and_public_fields_for_each_difficulty(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                name = LEVEL_NAMES[difficulty]
                mines = LEVEL_MINES[difficulty]
                safe_total = CELL_COUNT - mines
                game, data, rng, turn, clock = self.win_after(
                    difficulty, 21, seed=310 + mines,
                )
                view = game.public(data)
                self.assertEqual(view["difficulty"], difficulty)
                self.assertEqual(view["difficulty_name"], name)
                self.assertEqual(view["mines"], mines)
                self.assertEqual(view["safe_total"], safe_total)
                self.assertEqual(view["best_times"], {**NO_BEST, difficulty: 21})
                self.assertEqual(view["best_time"], 21)
                self.assertIs(view["new_best"], True)
                self.assertEqual(view["elapsed"], 21)
                self.assertIn(f"清场成功！{safe_total} 个安全格全部排查完", turn.facts)
                self.assertIn(f"{mines} 颗雷都已标出", turn.facts)
                self.assertIn(f"刷新「{name}」最佳用时：21 秒", turn.facts)
                self.assertIn("用时 21 秒", turn.facts)
                self.assertIn("操作", turn.facts)
                self.assertIn("再来一局", turn.facts)
                self.assertEqual(turn.outcome, "puzzle_win")
                self.assertTrue(turn.finished)
                self.assertEqual(turn.feeling, "impressed")
                self.assertTrue(turn.generated)
                self.assert_public_invariants(data)


class RestartTrustTests(MinesweeperTestCase):
    def test_restart_keeps_valid_difficulty_and_best_times_and_ignores_forged_state(self):
        previous = {
            "best_times": {"easy": 12, "standard": 9, "expert": 20},
            "difficulty": "expert", "difficulty_name": "标准",
            "mines": 8, "safe_total": 73, "best_time": 1, "new_best": True,
            "status": "won", "outcome": "puzzle_win", "finished": True, "ended": True,
            "rows": 9, "cols": 9, "revealed": [True] * CELL_COUNT,
            "flagged": [True] * CELL_COUNT, "mine_cells": list(MINE_TOP),
            "all_mines": list(MINE_TOP), "placed": True, "grid": [{"mine": True}] * CELL_COUNT,
            "started": True, "started_at": 1.0, "ended_at": 2.0, "moves": 99,
            "revealed_count": 81, "flags_used": 10, "flags_left": 0, "elapsed": 1,
            "hint": 0, "exploded": 0, "last_event": {"seq": 99, "type": "win"},
        }
        rng = ExplodingRng()
        fresh = self.game.restart({}, rng, previous)
        self.assertEqual(rng.calls, 0)
        self.assertEqual(set(fresh), STATE_KEYS)
        self.assertEqual(fresh["best_times"], {"easy": 12, "standard": 9, "expert": 20})
        self.assertEqual(fresh["difficulty"], "expert")
        self.assertEqual(fresh["mines"], LEVEL_MINES["expert"])
        self.assertIsNone(fresh["mine_cells"])
        self.assertFalse(fresh["placed"])
        self.assertEqual(fresh["revealed"], [False] * CELL_COUNT)
        self.assertEqual(fresh["flagged"], [False] * CELL_COUNT)
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["event_seq"], 0)
        self.assertEqual(fresh["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(fresh["status"], "ready")
        self.assertIsNone(fresh["started_at"])
        self.assertIsNone(fresh["ended_at"])
        self.assertIsNone(fresh["hint"])
        self.assertIsNone(fresh["exploded"])
        self.assertFalse(fresh["new_best"])
        view = self.assert_public_invariants(fresh)
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["difficulty_name"], "挑战")
        self.assertEqual(view["mines"], LEVEL_MINES["expert"])
        self.assertEqual(view["safe_total"], CELL_COUNT - LEVEL_MINES["expert"])
        self.assertEqual(view["best_time"], 20)
        self.assertEqual(view["best_times"], {"easy": 12, "standard": 9, "expert": 20})
        self.assertEqual([entry["best_time"] for entry in view["difficulties"]], [12, 9, 20])
        self.assertIs(view["new_best"], False)
        self.assertNotIn("all_mines", view)
        json.dumps(fresh, ensure_ascii=False, allow_nan=False)
        # The preserved level and records really drive the next round and switches.
        self.assertEqual(self.game.public(fresh)["best_time"], 20)
        turn = self.game.advance(fresh, level_payload("expert"), rng)
        self.assertIn("当前已经是", turn.facts)
        self.assertEqual(self.game.public(fresh)["best_time"], 20)
        turn = self.game.advance(fresh, level_payload("easy"), rng)
        self.assertIn("已切换", turn.facts)
        self.assertEqual(self.game.public(fresh)["best_time"], 12)
        turn = self.game.advance(fresh, level_payload("standard"), rng)
        self.assertEqual(self.game.public(fresh)["best_time"], 9)
        turn = self.game.advance(fresh, level_payload("expert"), rng)
        self.assertEqual(self.game.public(fresh)["best_time"], 20)

    def test_restart_drops_every_invalid_best_value_but_keeps_valid_ones(self):
        class ForgedInt(int):
            pass

        class IntLookalike:
            def __index__(self):
                return 12

            def __int__(self):
                return 12

        invalid_values = (
            True, False, 0, -1, -12, 1.0, 12.0, "12", None, [12], {"value": 12},
            MAX_BEST_TIME + 1, 10 ** 9, float("nan"), float("inf"), float("-inf"), -(10 ** 9),
            ForgedInt(12), ForgedInt(MAX_BEST_TIME), IntLookalike(),
        )
        for bad in invalid_values:
            with self.subTest(bad=repr(bad)):
                fresh = self.game.restart({}, ExplodingRng(), {
                    "best_times": {"easy": bad, "standard": 7, "expert": MAX_BEST_TIME},
                })
                self.assertEqual(
                    fresh["best_times"],
                    {"easy": None, "standard": 7, "expert": MAX_BEST_TIME},
                )
                view = self.assert_public_invariants(fresh)
                self.assertEqual(view["best_times"]["standard"], 7)
                self.assertEqual(view["best_times"]["easy"], None)
                self.assertEqual(view["best_times"]["expert"], MAX_BEST_TIME)
        valid = self.game.restart({}, ExplodingRng(), {
            "best_times": {"easy": MIN_BEST_TIME, "standard": 3600, "expert": MAX_BEST_TIME},
        })
        self.assertEqual(
            valid["best_times"],
            {"easy": MIN_BEST_TIME, "standard": 3600, "expert": MAX_BEST_TIME},
        )

    def test_restart_reads_only_safe_difficulty_and_best_times_from_previous_view(self):
        no_record_cases = (
            None, "previous", 42, [], ["best_times"], {"best": 3}, {"best_time": 5},
            {"best_times": None}, {"best_times": [1, 2, 3]}, {"best_times": "easy"},
            {"best_times": 12}, {"best_times": {"nightmare": 4, "EASY": 4}},
            {"best_times": {"easy": True}}, {"best_times": {"standard": 0}},
            {"difficulty_name": "挑战", "mines": 13, "safe_total": 68, "best": 3},
            {"difficulties": [
                {"id": "easy", "mines": 8, "best_time": 5},
                {"id": "standard", "mines": 10, "best_time": 6},
                {"id": "expert", "mines": 13, "best_time": 7},
            ]},
            {"best_time": 3, "best_times": {"nightmare": 4}},
        )
        for forged in no_record_cases:
            with self.subTest(forged=repr(forged)):
                fresh = self.game.restart({}, ExplodingRng(), forged)
                self.assertEqual(fresh["best_times"], NO_BEST)
                self.assertEqual(fresh["difficulty"], "standard")
                self.assertEqual(fresh["mines"], MINES)
                self.assertEqual(fresh["status"], "ready")
                self.assertFalse(fresh["placed"])
                self.assertIsNone(fresh["mine_cells"])
                view = self.assert_public_invariants(fresh)
                self.assertIsNone(view["best_time"])
                self.assertEqual(view["best_times"], NO_BEST)
                self.assertIs(view["new_best"], False)
        # A mapping mixed with forged state keeps its legal difficulty and
        # best_times, but never the forged board, counters or status.
        forged = {
            "best_times": {"easy": 11, "standard": 22, "expert": 33},
            "difficulty": "easy", "difficulty_name": "挑战",
            "mines": 13, "safe_total": 68, "placed": True,
            "mine_cells": list(MINE_TOP), "grid": [{"mine": True}] * CELL_COUNT,
            "revealed": [True] * CELL_COUNT, "flagged": [True] * CELL_COUNT,
            "status": "won", "started_at": 5.0, "moves": 7, "best_time": 1,
        }
        fresh = self.game.restart({}, ExplodingRng(), forged)
        self.assertEqual(fresh["best_times"], {"easy": 11, "standard": 22, "expert": 33})
        self.assertEqual(fresh["difficulty"], "easy")
        self.assertEqual(fresh["mines"], LEVEL_MINES["easy"])
        self.assertEqual(fresh["status"], "ready")
        self.assertFalse(fresh["placed"])
        self.assertIsNone(fresh["mine_cells"])
        self.assertEqual(fresh["moves"], 0)
        self.assertIsNone(fresh["started_at"])
        view = self.assert_public_invariants(fresh)
        self.assertEqual(view["difficulty"], "easy")
        self.assertEqual(view["difficulty_name"], "轻松")
        self.assertEqual(view["mines"], LEVEL_MINES["easy"])
        self.assertEqual(view["safe_total"], CELL_COUNT - LEVEL_MINES["easy"])
        self.assertEqual(view["best_time"], 11)
        self.assertEqual([entry["best_time"] for entry in view["difficulties"]], [11, 22, 33])
        self.assertIs(view["new_best"], False)
        # A valid difficulty survives even when best_times itself is forged.
        fresh = self.game.restart({}, ExplodingRng(), {
            "difficulty": "easy", "best_times": {"easy": "12", "expert": True},
        })
        self.assertEqual(fresh["difficulty"], "easy")
        self.assertEqual(fresh["mines"], LEVEL_MINES["easy"])
        self.assertEqual(fresh["best_times"], NO_BEST)
        self.assertEqual(self.game.public(fresh)["best_time"], None)

    def test_restart_preserves_records_across_again_and_switching_until_beaten(self):
        game, data, rng, turn, clock = self.win_after("standard", 14, seed=401, started=200.0)
        view = game.public(data)
        fresh = game.restart({}, ProbeRng(seed=77), view)
        self.assertEqual(fresh["best_times"], {"easy": None, "standard": 14, "expert": None})
        self.assertEqual(fresh["difficulty"], "standard")
        self.assertFalse(fresh["placed"])
        self.assertEqual(game.public(fresh)["best_time"], 14)
        self.assertIs(game.public(fresh)["new_best"], False)
        # Switching levels after "again" keeps all records.
        rng2 = ProbeRng(seed=78)
        switch = game.advance(fresh, level_payload("expert"), rng2)
        self.assertIn("已切换", switch.facts)
        self.assertFalse(fresh["placed"])
        self.assertEqual(game.public(fresh)["best_times"], {"easy": None, "standard": 14, "expert": None})
        self.assertEqual(game.public(fresh)["best_time"], None)
        self.assertEqual(game.public(fresh)["mines"], 13)
        self.assertEqual(game.public(fresh)["safe_total"], 68)
        # Win expert in 20 seconds; both records coexist.
        game.advance(fresh, payload("reveal", 40), rng2)
        clock.advance(20)
        last = None
        for index in range(CELL_COUNT):
            if index in fresh["mine_cells"] or fresh["revealed"][index] or fresh["flagged"][index]:
                continue
            last = game.advance(fresh, payload("reveal", index), rng2)
            if last.finished:
                break
        self.assertTrue(last.finished)
        self.assertEqual(last.outcome, "puzzle_win")
        self.assertEqual(fresh["best_times"], {"easy": None, "standard": 14, "expert": 20})
        view2 = game.public(fresh)
        self.assertEqual(view2["best_time"], 20)
        self.assertIs(view2["new_best"], True)
        # "Again" from that won expert view keeps expert selected and keeps both records.
        again = game.restart({}, ProbeRng(seed=79), view2)
        self.assertEqual(again["difficulty"], "expert")
        self.assertEqual(again["mines"], LEVEL_MINES["expert"])
        self.assertEqual(again["best_times"], {"easy": None, "standard": 14, "expert": 20})
        self.assertEqual(game.public(again)["best_time"], 20)
        self.assertEqual([entry["best_time"] for entry in game.public(again)["difficulties"]],
                         [None, 14, 20])

    def test_restart_from_a_legacy_view_without_best_times_starts_clean(self):
        ready_view = self.game.public(self.data)
        legacy_view = {
            key: value for key, value in ready_view.items()
            if key not in ("difficulty", "difficulty_name", "difficulties",
                           "best_time", "best_times", "new_best")
        }
        fresh = self.game.restart({}, ExplodingRng(), legacy_view)
        self.assertEqual(set(fresh), STATE_KEYS)
        self.assertEqual(fresh["best_times"], NO_BEST)
        self.assertEqual(fresh["difficulty"], "standard")
        self.assertEqual(fresh["mines"], MINES)
        view = self.assert_public_invariants(fresh)
        self.assertEqual(view["difficulty"], "standard")
        self.assertEqual(view["best_times"], NO_BEST)
        self.assertIsNone(view["best_time"])
        # Old views are also safe when they still carry board-like extras.
        legacy_with_extras = dict(legacy_view, mines=8, placed=True, best=4, grid=[{"mine": True}])
        fresh2 = self.game.restart({}, ExplodingRng(), legacy_with_extras)
        self.assertEqual(fresh2, fresh)
        self.assertEqual(self.game.restart({}, ExplodingRng(), None), fresh)
        self.assertEqual(self.game.restart({}, ExplodingRng(), []), fresh)

    def test_standard_to_expert_win_then_restart_keeps_expert_and_best_time(self):
        # win_after starts from the default standard board, switches to expert
        # before the first reveal, then clears all 68 safe cells in 21 seconds.
        game, data, rng, turn, clock = self.win_after("expert", 21, seed=411, started=300.0)
        view = game.public(data)
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(data["mines"], LEVEL_MINES["expert"])
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["best_time"], 21)
        self.assertEqual(view["best_times"], {"easy": None, "standard": None, "expert": 21})
        self.assertIs(view["new_best"], True)
        fresh = game.restart({}, ProbeRng(seed=412), view)
        self.assertEqual(fresh["difficulty"], "expert")
        self.assertEqual(fresh["mines"], LEVEL_MINES["expert"])
        self.assertEqual(fresh["best_times"], {"easy": None, "standard": None, "expert": 21})
        self.assertEqual(fresh["status"], "ready")
        self.assertFalse(fresh["placed"])
        self.assertEqual(fresh["revealed"], [False] * CELL_COUNT)
        self.assertEqual(fresh["flagged"], [False] * CELL_COUNT)
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["event_seq"], 0)
        self.assertIsNone(fresh["mine_cells"])
        self.assertIsNone(fresh["started_at"])
        self.assertIsNone(fresh["ended_at"])
        self.assertIsNone(fresh["hint"])
        self.assertIsNone(fresh["exploded"])
        self.assertFalse(fresh["new_best"])
        fresh_view = self.assert_public_invariants(fresh)
        self.assertEqual(fresh_view["difficulty"], "expert")
        self.assertEqual(fresh_view["difficulty_name"], "挑战")
        self.assertEqual(fresh_view["mines"], 13)
        self.assertEqual(fresh_view["safe_total"], 68)
        self.assertEqual(fresh_view["elapsed"], 0)
        self.assertFalse(fresh_view["started"])
        self.assertEqual(fresh_view["best_time"], 21)
        self.assertEqual(fresh_view["best_times"], {"easy": None, "standard": None, "expert": 21})
        self.assertEqual([entry["best_time"] for entry in fresh_view["difficulties"]],
                         [None, None, 21])
        self.assertIs(fresh_view["new_best"], False)
        self.assertNotIn("all_mines", fresh_view)
        # Before the first reveal the kept level is still switchable, switching
        # keeps every record, and the first reveal locks the chosen level again.
        second_rng = ProbeRng(seed=413)
        switch = game.advance(fresh, level_payload("standard"), second_rng)
        self.assertIn("已切换", switch.facts)
        self.assertEqual(second_rng.calls, 0)
        self.assertEqual(fresh["difficulty"], "standard")
        self.assertEqual(fresh["best_times"], {"easy": None, "standard": None, "expert": 21})
        self.assertIsNone(game.public(fresh)["best_time"])
        switch = game.advance(fresh, level_payload("expert"), second_rng)
        self.assertIn("已切换", switch.facts)
        self.assertEqual(game.public(fresh)["best_time"], 21)
        first = game.advance(fresh, payload("reveal", 40), second_rng)
        self.assertFalse(first.finished)
        self.assertEqual(len(fresh["mine_cells"]), LEVEL_MINES["expert"])
        self.assertEqual(second_rng.calls, 1)
        snapshot = copy.deepcopy(fresh)
        locked = game.advance(fresh, level_payload("easy"), second_rng)
        self.assertIn("锁定", locked.facts)
        self.assertEqual(fresh, snapshot)
        self.assertEqual(second_rng.calls, 1)

    def test_restart_after_a_win_loss_or_stop_keeps_the_previous_level(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty, ending="won"):
                game, data, rng, turn, clock = self.win_after(
                    difficulty, 18, seed=421, started=500.0)
                view = game.public(data)
                self.assertEqual(view["difficulty"], difficulty)
                again = game.restart({}, ProbeRng(seed=422), view)
                self.assertEqual(again["difficulty"], difficulty)
                self.assertEqual(again["mines"], LEVEL_MINES[difficulty])
                self.assertEqual(again["best_times"][difficulty], 18)
                again_view = self.assert_public_invariants(again)
                self.assertEqual(again_view["best_time"], 18)
            with self.subTest(difficulty=difficulty, ending="lost"):
                clock = FakeClock(700.0)
                game = MinesweeperGame(clock=clock)
                rng = ProbeRng(seed=431)
                data = game.start({}, rng)
                if difficulty != DEFAULT_DIFFICULTY:
                    game.advance(data, level_payload(difficulty), rng)
                game.advance(data, payload("reveal", 40), rng)
                clock.advance(5)
                mine = next(index for index in data["mine_cells"] if not data["revealed"][index])
                last = game.advance(data, payload("reveal", mine), rng)
                self.assertTrue(last.finished)
                self.assertEqual(last.outcome, "puzzle_over")
                lost = game.public(data)
                self.assertEqual(lost["difficulty"], difficulty)
                again = game.restart({}, ProbeRng(seed=432), lost)
                self.assertEqual(again["difficulty"], difficulty)
                self.assertEqual(again["mines"], LEVEL_MINES[difficulty])
                self.assertEqual(again["best_times"], NO_BEST)
            for started in (False, True):
                with self.subTest(difficulty=difficulty, ending="stopped", started=started):
                    game = MinesweeperGame(clock=FakeClock(800.0))
                    rng = ProbeRng(seed=433)
                    data = game.start({}, rng)
                    if difficulty != DEFAULT_DIFFICULTY:
                        game.advance(data, level_payload(difficulty), rng)
                    if started:
                        game.advance(data, payload("reveal", 40), rng)
                    game.concede(data)
                    stopped = game.public(data)
                    self.assertEqual(stopped["status"], "stopped")
                    self.assertEqual(stopped["difficulty"], difficulty)
                    again = game.restart({}, ProbeRng(seed=434), stopped)
                    self.assertEqual(again["difficulty"], difficulty)
                    self.assertEqual(again["mines"], LEVEL_MINES[difficulty])
                    self.assertEqual(again["best_times"], NO_BEST)

    def test_restart_falls_back_to_standard_for_missing_or_invalid_difficulty(self):
        records = {"easy": 12, "standard": 9, "expert": 20}
        invalid = (
            None, "", "nightmare", "Easy", "EXPERT", " expert", "expert ", "expert\n",
            "standard\x00", 0, 8, 13, True, False, 8.0, 13.0, ["expert"], ("expert",),
            {"id": "expert"}, {"difficulty": "expert"}, {"value": "expert"},
            {"expert": True}, b"expert", {"easy", "standard"}, object(),
        )
        for bad in invalid:
            with self.subTest(difficulty=type(bad).__name__ + ":" + repr(bad)):
                fresh = self.game.restart({}, ExplodingRng(), {
                    "difficulty": bad,
                    "difficulty_name": "挑战",
                    "mines": 13,
                    "safe_total": 68,
                    "best_time": 1,
                    "best_times": records,
                    "status": "won",
                    "placed": True,
                    "mine_cells": list(MINE_TOP),
                })
                self.assertEqual(fresh["difficulty"], "standard")
                self.assertEqual(fresh["mines"], MINES)
                self.assertEqual(fresh["best_times"], records)
                self.assertEqual(fresh["status"], "ready")
                self.assertFalse(fresh["placed"])
                self.assertIsNone(fresh["mine_cells"])
                view = self.assert_public_invariants(fresh)
                self.assertEqual(view["difficulty"], "standard")
                self.assertEqual(view["difficulty_name"], "标准")
                self.assertEqual(view["mines"], MINES)
                self.assertEqual(view["safe_total"], SAFE_TOTAL)
                self.assertEqual(view["best_time"], 9)
                self.assertEqual([entry["best_time"] for entry in view["difficulties"]],
                                 [12, 9, 20])
                json.dumps(fresh, ensure_ascii=False, allow_nan=False)
        # A legacy view that predates difficulty keeps its valid records on standard.
        legacy = {
            "best_times": records, "mines": 13, "safe_total": 68, "best_time": 1,
            "difficulty_name": "挑战", "status": "won", "placed": True,
            "mine_cells": list(MINE_TOP), "revealed": [True] * CELL_COUNT,
        }
        fresh = self.game.restart({}, ExplodingRng(), legacy)
        self.assertEqual(fresh["difficulty"], "standard")
        self.assertEqual(fresh["mines"], MINES)
        self.assertEqual(fresh["best_times"], records)
        self.assertEqual(self.game.public(fresh)["best_time"], 9)

    def test_restart_rejects_disguised_difficulty_and_non_mapping_views(self):
        class TrickyStr(str):
            def __eq__(self, other):
                return True

            def __hash__(self):
                return hash("expert")

        class Lookalike:
            id = "expert"
            value = "expert"
            name = "挑战"
            difficulty = "expert"
            best_times = {"expert": 20}

            def __eq__(self, other):
                return True

            def __hash__(self):
                return hash("expert")

            def __str__(self):
                return "expert"

        class Exploding:
            def __eq__(self, other):
                raise AssertionError("untrusted difficulty must not be compared")

            def __hash__(self):
                raise AssertionError("untrusted difficulty must not be hashed")

            def __str__(self):
                return "expert"

        disguised = (
            TrickyStr("expert"), TrickyStr("nightmare"), TrickyStr("standard"),
            Lookalike(), Exploding(),
        )
        for position, bad in enumerate(disguised):
            with self.subTest(forged=f"{position}:{type(bad).__name__}"):
                fresh = self.game.restart({}, ExplodingRng(), {
                    "difficulty": bad,
                    "best_times": {"easy": 12, "expert": 20},
                })
                self.assertEqual(fresh["difficulty"], "standard")
                self.assertEqual(fresh["mines"], MINES)
                self.assertEqual(fresh["best_times"],
                                 {"easy": 12, "standard": None, "expert": 20})
                view = self.assert_public_invariants(fresh)
                self.assertEqual(view["difficulty"], "standard")
                self.assertIsNone(view["best_time"])
                self.assertEqual([entry["best_time"] for entry in view["difficulties"]],
                                 [12, None, 20])
                json.dumps(fresh, ensure_ascii=False, allow_nan=False)
        # A forged previous_view that is not a mapping is ignored as a whole,
        # even when it exposes both safe-looking attributes.
        namespace = type("Namespace", (), {
            "difficulty": "expert", "best_times": {"expert": 20},
        })()
        for fake_view in (Lookalike(), Exploding(), namespace):
            with self.subTest(fake_view=type(fake_view).__name__):
                fresh = self.game.restart({}, ExplodingRng(), fake_view)
                self.assertEqual(fresh["difficulty"], "standard")
                self.assertEqual(fresh["mines"], MINES)
                self.assertEqual(fresh["best_times"], NO_BEST)
                self.assert_public_invariants(fresh)
        # A plain known difficulty is kept, but every other field of the view
        # is recomputed from scratch rather than copied.
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(valid=difficulty):
                fresh = self.game.restart({}, ExplodingRng(), {
                    "difficulty": difficulty,
                    "difficulty_name": "伪造",
                    "mines": 99,
                    "safe_total": 0,
                    "flags_left": 0,
                    "best_time": 1,
                    "best_times": {"expert": 20},
                    "new_best": True,
                    "status": "won",
                    "outcome": "puzzle_win",
                    "finished": True,
                    "ended": True,
                    "placed": True,
                    "mine_cells": list(MINE_TOP),
                    "revealed": [True] * CELL_COUNT,
                    "flagged": [True] * CELL_COUNT,
                    "moves": 99,
                    "hint": 0,
                    "exploded": 0,
                    "all_mines": list(MINE_TOP),
                    "grid": [{"mine": True}] * CELL_COUNT,
                })
                self.assertEqual(fresh["difficulty"], difficulty)
                self.assertEqual(fresh["mines"], LEVEL_MINES[difficulty])
                self.assertEqual(fresh["best_times"],
                                 {"easy": None, "standard": None, "expert": 20})
                self.assertEqual(fresh["status"], "ready")
                self.assertFalse(fresh["placed"])
                self.assertIsNone(fresh["mine_cells"])
                self.assertEqual(fresh["revealed"], [False] * CELL_COUNT)
                self.assertEqual(fresh["flagged"], [False] * CELL_COUNT)
                self.assertEqual(fresh["moves"], 0)
                self.assertFalse(fresh["new_best"])
                view = self.assert_public_invariants(fresh)
                self.assertEqual(view["difficulty"], difficulty)
                self.assertEqual(view["difficulty_name"], LEVEL_NAMES[difficulty])
                self.assertEqual(view["mines"], LEVEL_MINES[difficulty])
                self.assertEqual(view["safe_total"], CELL_COUNT - LEVEL_MINES[difficulty])
                self.assertEqual(view["best_time"], 20 if difficulty == "expert" else None)
                self.assertEqual(view["best_times"],
                                 {"easy": None, "standard": None, "expert": 20})
                self.assertEqual(view["moves"], 0)
                self.assertEqual(view["revealed_count"], 0)
                self.assertFalse(view["started"])
                self.assertIs(view["new_best"], False)
                self.assertNotIn("all_mines", view)
                json.dumps(fresh, ensure_ascii=False, allow_nan=False)


class LegacyCompatibilityTests(MinesweeperTestCase):
    @staticmethod
    def _legacy(data):
        legacy = copy.deepcopy(data)
        for key in ("difficulty", "best_times", "new_best", "paused_at"):
            legacy.pop(key, None)
        return legacy

    def test_legacy_ready_state_without_difficulty_falls_back_to_standard(self):
        legacy = self._legacy(self.data)
        self.assertNotIn("difficulty", legacy)
        self.assertNotIn("best_times", legacy)
        self.assertNotIn("new_best", legacy)
        self.assertEqual(set(legacy), STATE_KEYS - {"difficulty", "best_times", "new_best", "paused_at"})
        view = self.assert_public_invariants(legacy)
        self.assertEqual(view["difficulty"], "standard")
        self.assertEqual(view["difficulty_name"], "标准")
        self.assertEqual(view["mines"], MINES)
        self.assertEqual(view["safe_total"], SAFE_TOTAL)
        self.assertEqual(view["flags_left"], MINES)
        self.assertEqual(view["best_times"], NO_BEST)
        self.assertIsNone(view["best_time"])
        self.assertIs(view["new_best"], False)
        self.assertEqual(
            [entry["id"] for entry in view["difficulties"]],
            ["easy", "standard", "expert"],
        )
        # Legacy state can still be played and keeps using the standard rules.
        turn = self.game.advance(legacy, payload("flag", 0), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.game.public(legacy)["flags_left"], MINES - 1)
        turn = self.game.advance(legacy, payload("reveal", 40), self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("首击安全", turn.facts)
        self.assertEqual(self.rng.calls, 1)
        self.assertEqual(legacy["status"], "playing")
        view = self.assert_public_invariants(legacy)
        self.assertEqual(view["difficulty"], "standard")
        self.assertEqual(view["mines"], MINES)
        self.assertEqual(view["safe_total"], SAFE_TOTAL)
        self.assertEqual(view["flags_left"], MINES - 1)
        self.assertEqual(len(legacy["mine_cells"]), MINES)
        # The first reveal locks the fallback level: a switch is refused.
        snapshot = copy.deepcopy(legacy)
        turn = self.game.advance(legacy, level_payload("easy"), self.rng)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(legacy, snapshot)
        self.assertEqual(self.rng.calls, 1)

    def test_legacy_midgame_state_can_finish_and_records_standard_best(self):
        self.reveal(40)
        self.clock.advance(9)
        legacy = self._legacy(self.data)
        self.assertNotIn("difficulty", legacy)
        self.assertNotIn("best_times", legacy)
        self.game.hint(legacy)
        hint = legacy["hint"]
        self.assertIsNotNone(hint)
        self.assertNotIn(hint, legacy["mine_cells"])
        self.assertFalse(legacy["revealed"][hint])
        turn = self.finish_win(legacy, self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertNotIn("首击", turn.facts)
        view = self.assert_public_invariants(legacy)
        self.assertEqual(view["difficulty"], "standard")
        self.assertEqual(view["mines"], MINES)
        self.assertEqual(view["safe_total"], SAFE_TOTAL)
        self.assertEqual(view["elapsed"], 9)
        self.assertEqual(view["best_times"], {"easy": None, "standard": 9, "expert": None})
        self.assertEqual(view["best_time"], 9)
        self.assertIs(view["new_best"], True)
        self.assertIs(view["last_event"]["new_best"], True)
        self.assertEqual(legacy["best_times"], {"easy": None, "standard": 9, "expert": None})
        self.assertIn("刷新「标准」最佳用时：9 秒", turn.facts)
        self.assertEqual(self.rng.calls, 1)
        # The freshly written record survives another round.
        again = self.game.restart({}, ExplodingRng(), view)
        self.assertEqual(again["best_times"], {"easy": None, "standard": 9, "expert": None})
        self.assertEqual(again["difficulty"], "standard")

    def test_legacy_ended_state_without_difficulty_still_projects_safely(self):
        won, rng, _ = self.layout_data(MINE_TOP, first=40)
        legacy = self._legacy(won)
        view = self.assert_public_invariants(legacy)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["difficulty"], "standard")
        self.assertEqual(view["mines"], MINES)
        self.assertEqual(view["all_mines"], sorted(MINE_TOP))
        self.assertEqual(view["best_times"], NO_BEST)
        self.assertIsNone(view["best_time"])
        self.assertIs(view["new_best"], False)
        # An ended legacy round simply refuses further moves.
        snapshot = copy.deepcopy(legacy)
        turn = self.game.advance(legacy, payload("reveal", 0), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(legacy, snapshot)
        self.assertEqual(self.rng.calls, 0)

    def test_corrupted_difficulty_or_mismatched_mine_count_is_rejected_safely(self):
        for difficulty, mines in (("nightmare", MINES), ("easy", MINES), ("expert", MINES),
                                  ("standard", 13), ("standard", True), (8, MINES)):
            with self.subTest(difficulty=difficulty, mines=mines):
                corrupt = copy.deepcopy(self.data)
                corrupt["difficulty"] = difficulty
                corrupt["mines"] = mines
                snapshot = copy.deepcopy(corrupt)
                turn = self.game.advance(corrupt, payload("reveal", 40), self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertEqual(corrupt, snapshot)
                self.assertEqual(self.rng.calls, 0)
                # Reading the corrupted state still falls back rather than raising.
                view = self.game.public(corrupt)
                self.assertEqual(view["difficulty"], "standard")
                self.assertEqual(view["mines"], MINES)
                self.assertEqual(view["safe_total"], SAFE_TOTAL)
                json.dumps(view, ensure_ascii=False, allow_nan=False)
                if difficulty == "standard" and mines in (13, True):
                    # Valid difficulty but mismatched mine count: falls back in reads.
                    self.assertEqual(view["flags_left"], MINES)

    def test_legacy_flag_and_hint_rules_are_unchanged(self):
        legacy = self._legacy(self.data)
        for index in range(MINES):
            self.assertFalse(self.game.advance(legacy, payload("flag", index), self.rng).finished)
        view = self.game.public(legacy)
        self.assertEqual(view["flags_used"], MINES)
        self.assertEqual(view["flags_left"], 0)
        snapshot = copy.deepcopy(legacy)
        turn = self.game.advance(legacy, payload("flag", MINES), self.rng)
        self.assertIn("用完", turn.facts)
        self.assertEqual(legacy, snapshot)
        turn = self.game.hint(legacy)
        self.assertIn("第一格", turn.facts)
        self.assertIsNone(legacy["hint"])
        self.assertEqual(legacy, snapshot)
        self.assertEqual(self.rng.calls, 0)


class LevelCopyTests(MinesweeperTestCase):
    def test_opening_mentions_the_current_level_all_choices_and_best_time(self):
        for difficulty in DIFFICULTY_ORDER:
            with self.subTest(difficulty=difficulty):
                self.use_level(difficulty)
                turn = self.game.opening(self.data)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.generated)
                self.assertFalse(turn.finished)
                for keyword in ("9×9", f"{LEVEL_MINES[difficulty]} 颗雷", str(CELL_COUNT - LEVEL_MINES[difficulty]),
                                "首击", "插旗模式", "和值展开", LEVEL_NAMES[difficulty],
                                "轻松 8 雷", "标准 10 雷", "挑战 13 雷", "最佳用时"):
                    self.assertIn(keyword, turn.facts)

    def test_instructions_cover_all_levels_protocol_best_times_and_outcomes(self):
        for data in ({}, self.data):
            text = self.game.instructions(data)
            for keyword in (
                "9×9", "10 颗雷", "71", "首击", "3×3", "级联", "和值展开", "随机",
                "puzzle_win", "puzzle_over", "stopped", "all_mines", "hint",
                "reveal", "flag", "chord", "提示", "幂等",
                "轻松", "标准", "挑战", "8 雷", "13 雷", "73", "68",
                "level", "best_times", "new_best", "previous_view", "拒绝", "锁定",
                "沿用为上一局难度", "回退 standard", "新一局首击前仍可切换难度",
            ):
                self.assertIn(keyword, text)
            self.assertNotIn("新一局难度回到 standard", text)
        self.assertIn("当前难度为「挑战」", self.game.instructions({"difficulty": "expert"}))
        self.assertIn("13 颗雷、68 个安全格", self.game.instructions({"difficulty": "expert"}))
        self.assertIn("当前难度为「轻松」", self.game.instructions({"difficulty": "easy"}))

    def test_describe_action_handles_level_payloads_without_mutating_state(self):
        snapshot = copy.deepcopy(self.data)
        calls = self.rng.calls
        self.assertEqual(self.game.describe_action(self.data, level_payload("easy")),
                         "切换到「轻松」难度（8 雷）")
        self.assertEqual(self.game.describe_action(self.data, level_payload("expert")),
                         "切换到「挑战」难度（13 雷）")
        self.assertEqual(self.game.describe_action(self.data, level_payload("standard")),
                         "确认继续使用「标准」难度（10 雷）")
        self.assertEqual(self.game.describe_action(None, level_payload("easy")),
                         "切换到「轻松」难度（8 雷）")
        for raw in ({"action": "level", "value": "nightmare"},
                    '{"action":"level","value":"Easy"}',
                    '{"action":"level","value":"easy","index":40}'):
            self.assertIn("无效", self.game.describe_action(self.data, raw))
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.rng.calls, calls)
        self.level("expert")
        self.assertEqual(self.game.describe_action(self.data, level_payload("standard")),
                         "切换到「标准」难度（10 雷）")
        self.reveal(40)
        locked = copy.deepcopy(self.data)
        self.assertEqual(self.game.describe_action(self.data, level_payload("easy")),
                         "尝试在难度锁定后切换难度（没有生效）")
        self.assertIn("已经翻开", self.game.describe_action(self.data, payload("reveal", 40)))
        self.assertEqual(self.data, locked)

    def test_scene_details_carry_difficulty_best_time_and_new_record(self):
        self.use_level("expert")
        self.reveal(40)
        self.clock.advance(25)
        turn = self.finish_win(self.data, self.rng)
        self.assertTrue(turn.finished)
        view = self.assert_public_invariants()
        details = self.game.scene_details(view)
        self.assertEqual(details["difficulty"], "expert")
        self.assertEqual(details["difficulty_name"], "挑战")
        self.assertEqual(details["mines"], 13)
        self.assertEqual(details["safe_total"], 68)
        self.assertEqual(details["progress"], "68/68")
        self.assertEqual(details["flags_used"], 13)
        self.assertEqual(details["flags_left"], 0)
        self.assertEqual(details["elapsed"], 25)
        self.assertEqual(details["best_time"], 25)
        self.assertIs(details["new_best"], True)
        self.assertIn("「挑战」13 雷", details["summary"])
        self.assertIn("清场成功", details["summary"])
        self.assertIn("刷新「挑战」最佳用时：25 秒", details["summary"])
        json.dumps(details, ensure_ascii=False, allow_nan=False)
        # A later loss in the same level reports the kept record without a new best.
        again = self.game.restart({}, self.rng, view)
        self.use_level("expert", data=again)
        self.reveal(40, data=again)
        self.clock.advance(8)
        mine = next(index for index in again["mine_cells"] if not again["revealed"][index])
        self.reveal(mine, data=again)
        lost_details = self.game.scene_details(self.game.public(again))
        self.assertEqual(lost_details["status"], "lost")
        self.assertEqual(lost_details["outcome"], "puzzle_over")
        self.assertEqual(lost_details["mines"], 13)
        self.assertEqual(lost_details["best_time"], 25)
        self.assertIs(lost_details["new_best"], False)
        self.assertNotIn("刷新", lost_details["summary"])
        self.assertIn("「挑战」13 雷", lost_details["summary"])
        # Ready expert view reports the level and its saved best too.
        ready = self.game.restart({}, self.rng, self.game.public(self.data))
        self.use_level("expert", data=ready)
        ready_details = self.game.scene_details(self.game.public(ready))
        self.assertEqual(ready_details["difficulty"], "expert")
        self.assertEqual(ready_details["mines"], 13)
        self.assertEqual(ready_details["safe_total"], 68)
        self.assertEqual(ready_details["progress"], "0/68")
        self.assertEqual(ready_details["best_time"], 25)
        self.assertIs(ready_details["new_best"], False)
        self.assertIn("尚未翻开第一格", ready_details["summary"])

    def test_scene_details_defaults_to_standard_for_legacy_views(self):
        ready = self.game.scene_details({"status": "ready", "revealed_count": 0})
        self.assertEqual(ready["difficulty"], "standard")
        self.assertEqual(ready["mines"], MINES)
        self.assertEqual(ready["safe_total"], SAFE_TOTAL)
        self.assertIsNone(ready["best_time"])
        self.assertIs(ready["new_best"], False)
        for garbage in (None, "view", [], 42):
            self.assertIsNone(self.game.scene_details(garbage))
        garbage = self.game.scene_details({
            "difficulty": "nightmare", "mines": "x", "safe_total": -5,
            "best_times": {"easy": True, "standard": "9", "expert": 0},
            "best_time": -3, "new_best": True, "status": "won",
        })
        self.assertEqual(garbage["difficulty"], "standard")
        self.assertEqual(garbage["mines"], MINES)
        self.assertEqual(garbage["safe_total"], SAFE_TOTAL)
        self.assertIsNone(garbage["best_time"])
        self.assertIs(garbage["new_best"], False)
        json.dumps(garbage, ensure_ascii=False, allow_nan=False)


class PauseResumeTests(MinesweeperTestCase):
    """Room pause/resume hooks freeze the server clock and keep best times honest."""

    def test_base_game_hooks_are_optional_side_effect_free_noops(self):
        base = Game()
        payload_data = {"started_at": 10.0, "status": "playing", "items": [1, 2]}
        snapshot = copy.deepcopy(payload_data)
        self.assertIsNone(base.on_pause(payload_data, 99.0))
        self.assertIsNone(base.on_resume(payload_data, 120.0))
        self.assertEqual(payload_data, snapshot)
        for bad in (None, [], "x", 3, True):
            self.assertIsNone(base.on_pause(bad, 1.0))
            self.assertIsNone(base.on_resume(bad, 1.0))
        # Every mined game handler exposes the two hooks through the base class.
        self.assertTrue(callable(MinesweeperGame.on_pause))
        self.assertTrue(callable(MinesweeperGame.on_resume))
        self.assertIsNot(MinesweeperGame.on_pause, Game.on_pause)
        self.assertIsNot(MinesweeperGame.on_resume, Game.on_resume)

    def test_pause_freezes_elapsed_and_resume_excludes_paused_time_from_best(self):
        self.reveal(40)
        self.assertEqual(self.data["started_at"], 100.0)
        self.clock.advance(10.0)
        self.assertEqual(self.assert_public_invariants()["elapsed"], 10)
        calls = self.rng.calls

        self.game.on_pause(self.data, 110.0)
        self.assertEqual(self.data["paused_at"], 110.0)
        self.assertEqual(self.data["started_at"], 100.0)
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.rng.calls, calls)
        paused_view = self.assert_public_invariants()
        self.assertEqual(paused_view["elapsed"], 10)
        self.assertEqual(paused_view["status"], "playing")
        self.assertTrue(paused_view["started"])
        self.assertEqual(paused_view["started_at"], 100.0)
        self.assertNotIn("paused_at", paused_view)

        self.clock.advance(40.0)  # now 150 while the room sits paused
        self.assertEqual(self.assert_public_invariants()["elapsed"], 10)
        self.assertEqual(self.data["paused_at"], 110.0)

        self.game.on_resume(self.data, 150.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertAlmostEqual(self.data["started_at"], 140.0)
        resumed_view = self.assert_public_invariants()
        self.assertEqual(resumed_view["elapsed"], 10)
        self.assertEqual(resumed_view["started_at"], 140.0)
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.rng.calls, calls)

        self.clock.advance(15.0)  # 165: only post-resume play time counts
        self.assertEqual(self.assert_public_invariants()["elapsed"], 25)
        turn = self.finish_win(self.data, self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(self.data["ended_at"], 165.0)
        self.assertAlmostEqual(self.data["started_at"], 140.0)
        view = self.assert_public_invariants()
        self.assertEqual(view["elapsed"], 25)
        self.assertEqual(view["best_times"], {"easy": None, "standard": 25, "expert": None})
        self.assertEqual(view["best_time"], 25)
        self.assertIs(view["new_best"], True)
        self.assertIs(view["last_event"]["new_best"], True)
        self.assertIn("用时 25 秒", turn.facts)
        self.assertIn("刷新「标准」最佳用时：25 秒", turn.facts)
        self.assertNotIn("用时 65 秒", turn.facts)

    def test_pause_does_not_start_an_unstarted_round(self):
        snapshot = copy.deepcopy(self.data)
        self.game.on_pause(self.data, 150.0)
        self.assertEqual(self.data, snapshot)
        self.assertIsNone(self.data["paused_at"])
        self.game.on_resume(self.data, 180.0)
        self.assertEqual(self.data, snapshot)
        # Pre-game flags still do not start the timer, so a pause is a no-op too.
        self.flag(0)
        self.flag(9)
        self.clock.advance(25.0)
        snapshot = copy.deepcopy(self.data)
        self.game.on_pause(self.data, self.clock.now)
        self.assertEqual(self.data, snapshot)
        self.assertIsNone(self.data["paused_at"])
        view = self.assert_public_invariants()
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["started"])
        self.game.on_resume(self.data, self.clock.now + 5.0)
        self.assertEqual(self.data, snapshot)
        self.assertIsNone(self.data["started_at"])
        self.assertEqual(self.rng.calls, 0)
        # The first real reveal still starts the clock normally afterwards.
        self.reveal(40)
        self.assertEqual(self.data["started_at"], 125.0)
        self.assertEqual(self.assert_public_invariants()["elapsed"], 0)

    def test_repeated_pause_and_resume_notifications_are_idempotent(self):
        self.reveal(40)
        self.clock.advance(10.0)  # 110
        self.game.on_pause(self.data, 110.0)
        self.game.on_pause(self.data, 120.0)
        self.game.on_pause(self.data, 130.0)
        self.assertEqual(self.data["paused_at"], 110.0)
        self.clock.advance(40.0)  # 150
        self.assertEqual(self.assert_public_invariants()["elapsed"], 10)
        self.game.on_resume(self.data, 150.0)
        self.assertAlmostEqual(self.data["started_at"], 140.0)
        self.assertIsNone(self.data["paused_at"])
        # Extra resume notifications must not shift started_at again.
        self.game.on_resume(self.data, 180.0)
        self.game.on_resume(self.data, 190.0)
        self.assertAlmostEqual(self.data["started_at"], 140.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertEqual(self.assert_public_invariants()["elapsed"], 10)
        # A second pause cycle is measured from the already shifted start.
        self.clock.advance(5.0)  # 155 -> elapsed 15
        self.game.on_pause(self.data, 155.0)
        self.clock.advance(20.0)  # 175
        self.assertEqual(self.assert_public_invariants()["elapsed"], 15)
        self.game.on_resume(self.data, 175.0)
        self.assertAlmostEqual(self.data["started_at"], 160.0)
        self.assertIsNone(self.data["paused_at"])
        self.clock.advance(5.0)  # 180 -> elapsed 20
        self.assertEqual(self.assert_public_invariants()["elapsed"], 20)

    def test_invalid_hook_arguments_are_ignored(self):
        self.reveal(40)
        self.clock.advance(10.0)  # 110
        snapshot = copy.deepcopy(self.data)
        for bad in (None, True, False, "120", [], {}, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=repr(bad)):
                self.game.on_pause(self.data, bad)
                self.assertEqual(self.data, snapshot)
        # A pause timestamp earlier than started_at is not a usable marker.
        self.game.on_pause(self.data, 50.0)
        self.assertEqual(self.data, snapshot)
        self.game.on_resume(self.data, 120.0)
        self.assertEqual(self.data, snapshot)
        self.game.on_resume(self.data, None)
        self.assertEqual(self.data, snapshot)
        # Non-dict data never raises.
        for bad_data in (None, [], "x", 42, True):
            self.game.on_pause(bad_data, 1.0)
            self.game.on_resume(bad_data, 1.0)
        # Once paused, an invalid resume time keeps the marker and the frozen view.
        self.game.on_pause(self.data, 110.0)
        self.assertEqual(self.data["paused_at"], 110.0)
        self.clock.advance(30.0)  # 140
        for bad in (None, True, "150", float("nan"), float("inf")):
            with self.subTest(resume_bad=repr(bad)):
                self.game.on_resume(self.data, bad)
                self.assertEqual(self.data["paused_at"], 110.0)
                self.assertEqual(self.assert_public_invariants()["elapsed"], 10)
        self.game.on_resume(self.data, 140.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertAlmostEqual(self.data["started_at"], 130.0)

    def test_legacy_state_without_paused_at_keeps_old_timing_and_gains_marker(self):
        self.reveal(40)
        legacy = copy.deepcopy(self.data)
        legacy.pop("paused_at")
        self.assertNotIn("paused_at", legacy)
        self.clock.advance(10.0)  # 110
        self.assertEqual(self.assert_public_invariants(legacy)["elapsed"], 10)
        self.clock.advance(5.0)  # 115
        self.assertEqual(self.assert_public_invariants(legacy)["elapsed"], 15)
        # Resume without a marker is a safe no-op for legacy saves.
        self.game.on_resume(legacy, 120.0)
        self.assertNotIn("paused_at", legacy)
        self.assertAlmostEqual(legacy["started_at"], 100.0)
        # Pause creates the marker and freezes the clock from then on.
        self.game.on_pause(legacy, 115.0)
        self.assertEqual(legacy["paused_at"], 115.0)
        self.clock.advance(50.0)  # 165
        self.assertEqual(self.assert_public_invariants(legacy)["elapsed"], 15)
        self.game.on_resume(legacy, 165.0)
        self.assertIsNone(legacy["paused_at"])
        self.assertAlmostEqual(legacy["started_at"], 150.0)
        self.assertEqual(self.assert_public_invariants(legacy)["elapsed"], 15)
        self.clock.advance(5.0)  # 170 -> 20
        self.assertEqual(self.assert_public_invariants(legacy)["elapsed"], 20)
        turn = self.finish_win(legacy, self.rng)
        self.assertEqual(turn.outcome, "puzzle_win")
        view = self.assert_public_invariants(legacy)
        self.assertEqual(view["elapsed"], 20)
        self.assertEqual(view["best_times"], {"easy": None, "standard": 20, "expert": None})
        self.assertIs(view["new_best"], True)
        self.assertIn("用时 20 秒", turn.facts)

    def test_malformed_paused_at_marker_is_recovered_safely(self):
        self.reveal(40)
        self.clock.advance(10.0)  # 110
        corrupt = copy.deepcopy(self.data)
        corrupt["paused_at"] = "soon"
        self.assertEqual(self.assert_public_invariants(corrupt)["elapsed"], 10)
        self.clock.advance(5.0)  # 115 -> malformed marker falls back to the clock
        self.assertEqual(self.assert_public_invariants(corrupt)["elapsed"], 15)
        # A fresh pause overwrites a malformed marker with the first valid time.
        self.game.on_pause(corrupt, 115.0)
        self.assertEqual(corrupt["paused_at"], 115.0)
        self.clock.advance(25.0)  # 140
        self.assertEqual(self.assert_public_invariants(corrupt)["elapsed"], 15)
        self.game.on_resume(corrupt, 140.0)
        self.assertIsNone(corrupt["paused_at"])
        self.assertAlmostEqual(corrupt["started_at"], 125.0)
        self.assertEqual(self.assert_public_invariants(corrupt)["elapsed"], 15)
        # A non-numeric marker is simply cleared by resume, never raising.
        other = copy.deepcopy(self.data)
        other["paused_at"] = {"bad": 1}
        self.game.on_resume(other, 140.0)
        self.assertIsNone(other["paused_at"])
        self.assertAlmostEqual(other["started_at"], 100.0)
        # A resume earlier than the marker adds no time but still unfreezes.
        self.game.on_pause(other, 150.0)
        self.game.on_resume(other, 130.0)
        self.assertIsNone(other["paused_at"])
        self.assertAlmostEqual(other["started_at"], 100.0)
        # A numeric marker from before the round started is stale, not a pause:
        # elapsed falls back to the clock, resume clears it and pause overwrites it.
        stale = copy.deepcopy(self.data)
        stale["paused_at"] = 50.0
        self.assertEqual(self.assert_public_invariants(stale)["elapsed"], 40)
        self.game.on_resume(stale, 140.0)
        self.assertIsNone(stale["paused_at"])
        self.assertAlmostEqual(stale["started_at"], 100.0)
        self.assertEqual(self.assert_public_invariants(stale)["elapsed"], 40)
        stale["paused_at"] = 50.0
        self.game.on_pause(stale, 140.0)
        self.assertEqual(stale["paused_at"], 140.0)
        self.clock.advance(30.0)  # 170
        self.assertEqual(self.assert_public_invariants(stale)["elapsed"], 40)

    def test_pause_resume_preserve_board_hint_moves_rng_and_difficulty(self):
        self.use_level("expert")
        self.reveal(40)
        covered = next(index for index in range(CELL_COUNT)
                       if not self.data["revealed"][index] and not self.data["flagged"][index])
        self.flag(covered)
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.clock.advance(8.0)  # 108
        before = copy.deepcopy(self.data)
        before_start = before.pop("started_at")
        before.pop("paused_at")
        calls = self.rng.calls

        self.game.on_pause(self.data, self.clock.now)
        paused = copy.deepcopy(self.data)
        self.assertEqual(paused.pop("paused_at"), self.clock.now)
        self.assertEqual(paused.pop("started_at"), before_start)
        self.assertEqual(paused, before)
        self.assertEqual(self.rng.calls, calls)

        self.clock.advance(22.0)  # 130
        self.assertEqual(self.assert_public_invariants()["elapsed"], 8)
        self.assertEqual(self.assert_public_invariants()["hint"], before["hint"])
        self.game.on_resume(self.data, self.clock.now)
        resumed = copy.deepcopy(self.data)
        self.assertIsNone(resumed.pop("paused_at"))
        self.assertAlmostEqual(resumed.pop("started_at"), before_start + 22.0)
        self.assertEqual(resumed, before)
        self.assertEqual(self.rng.calls, calls)
        self.assertEqual(self.data["difficulty"], "expert")
        self.assertEqual(self.data["mines"], 13)
        view = self.assert_public_invariants()
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["elapsed"], 8)
        self.assertEqual(view["hint"], before["hint"])
        self.assertEqual(view["moves"], before["moves"])
        self.assertEqual(view["best_times"], NO_BEST)  # pausing never writes a record

    def test_terminal_rounds_ignore_pause_and_resume(self):
        won, rng, _ = self.layout_data(MINE_TOP, first=40)
        snapshot = copy.deepcopy(won)
        for now in (100.0, 250.0, None, True, float("nan")):
            with self.subTest(now=repr(now)):
                self.game.on_pause(won, now)
                self.game.on_resume(won, 300.0 if now is None else now)
                self.assertEqual(won, snapshot)
        self.assertEqual(self.game.public(won)["elapsed"], 0)
        self.assertEqual(self.game.public(won)["best_times"]["standard"], 1)
        self.assert_public_invariants(won)

        lost = self.game.start({}, self.rng)
        self.reveal(40, data=lost)
        self.clock.advance(11.2)  # 111.2
        mine = next(index for index in lost["mine_cells"]
                    if not lost["revealed"][index] and not lost["flagged"][index])
        self.reveal(mine, data=lost)
        self.assertEqual(lost["status"], "lost")
        snapshot = copy.deepcopy(lost)
        self.game.on_pause(lost, self.clock.now)
        self.game.on_resume(lost, self.clock.now + 50.0)
        self.assertEqual(lost, snapshot)
        self.assertEqual(self.game.public(lost)["elapsed"], 11)
        self.assertEqual(lost["best_times"], NO_BEST)

        stopped = self.game.start({}, self.rng)
        self.reveal(40, data=stopped)
        self.clock.advance(7.0)
        self.game.concede(stopped)
        snapshot = copy.deepcopy(stopped)
        self.game.on_pause(stopped, self.clock.now)
        self.game.on_resume(stopped, self.clock.now + 30.0)
        self.assertEqual(stopped, snapshot)
        self.assertEqual(self.game.public(stopped)["elapsed"], 7)
        self.assertEqual(stopped["best_times"], NO_BEST)

    def test_losing_or_conceding_while_paused_freezes_elapsed_at_the_pause_marker(self):
        # Conceding from the pause menu: ended_at is later, elapsed stays frozen.
        self.reveal(40)
        self.clock.advance(10.0)  # 110
        self.game.on_pause(self.data, 110.0)
        self.clock.advance(30.0)  # 140
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(self.data["ended_at"], 140.0)
        self.assertEqual(self.data["paused_at"], 110.0)
        view = self.assert_public_invariants()
        self.assertEqual(view["elapsed"], 10)
        self.assertEqual(view["best_times"], NO_BEST)
        self.assertIn("用时 10 秒", turn.facts)

        lost = self.game.start({}, self.rng)
        self.reveal(40, data=lost)
        self.clock.advance(10.0)  # 150
        self.game.on_pause(lost, 150.0)
        self.clock.advance(40.0)  # 190
        mine = next(index for index in lost["mine_cells"]
                    if not lost["revealed"][index] and not lost["flagged"][index])
        turn = self.reveal(mine, data=lost)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(lost["ended_at"], 190.0)
        self.assertEqual(lost["paused_at"], 150.0)
        self.assertEqual(self.assert_public_invariants(lost)["elapsed"], 10)
        self.assertEqual(lost["best_times"], NO_BEST)
        self.assertIn("用时 10 秒", turn.facts)

    def test_a_win_while_paused_uses_the_pause_cutoff_and_resume_keeps_it(self):
        data, rng, _ = self.layout_data(MINE_WALL, first=80)
        self.clock.advance(10.0)  # 110
        self.game.on_pause(data, 110.0)
        self.clock.advance(25.0)  # 135
        turn = self.finish_win(data, rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        first = self.game.public(data)
        self.assertEqual(data["ended_at"], 135.0)
        self.assertEqual(data["paused_at"], 110.0)
        self.assertEqual(first["elapsed"], 10)
        self.assertEqual(first["best_times"], {"easy": None, "standard": 10, "expert": None})
        self.assertIs(first["new_best"], True)
        self.assertIn("用时 10 秒", turn.facts)
        self.assertIn("刷新「标准」最佳用时：10 秒", turn.facts)
        # A later resume (never the normal path) must keep the frozen elapsed.
        self.game.on_resume(data, 150.0)
        self.assertIsNone(data["paused_at"])
        self.assertAlmostEqual(data["started_at"], 125.0)
        second = self.assert_public_invariants(data)
        self.assertEqual(second["elapsed"], 10)
        self.assertEqual(second["best_time"], 10)
        self.assertEqual(second["best_times"], {"easy": None, "standard": 10, "expert": None})
        self.assertIs(second["new_best"], True)
        self.assertAlmostEqual(second["started_at"], 125.0)
        before = copy.deepcopy(data)
        self.game.on_resume(data, 999.0)
        self.assertEqual(data, before)

    def test_new_rounds_and_level_switches_reset_paused_at_and_ignore_forged_values(self):
        self.reveal(40)
        self.clock.advance(10.0)
        self.game.on_pause(self.data, self.clock.now)
        self.assertIsNotNone(self.data["paused_at"])
        forged = self.game.public(self.data)
        forged["paused_at"] = 9.0
        forged["paused_times"] = {"standard": 5}
        fresh = self.game.restart({}, ProbeRng(seed=9), forged)
        self.assertIsNone(fresh["paused_at"])
        self.assertIsNone(fresh["started_at"])
        self.assertEqual(fresh["difficulty"], "standard")
        self.assertEqual(fresh["status"], "ready")
        self.assertEqual(set(fresh), STATE_KEYS)
        self.assertEqual(self.assert_public_invariants(fresh)["elapsed"], 0)
        # Switching difficulty in the ready stage keeps the fresh marker empty.
        turn = self.game.advance(fresh, level_payload("expert"), ProbeRng(seed=10))
        self.assertIn("已切换", turn.facts)
        self.assertIsNone(fresh["paused_at"])
        self.assertEqual(fresh["difficulty"], "expert")
        # A paused expert round restarted with its public view keeps the level
        # and best times, yet starts a clean unpaused round.
        fresh["best_times"]["expert"] = 33
        fresh = self.game.restart({}, ProbeRng(seed=11), self.game.public(fresh))
        self.assertEqual(fresh["difficulty"], "expert")
        self.assertEqual(fresh["best_times"]["expert"], 33)
        self.assertIsNone(fresh["paused_at"])


class RecordingHookGame(Game):
    name = "hook probe"

    def __init__(self, fail=False):
        self.fail = fail
        self.events = []

    def on_pause(self, data, now):
        self.events.append(("pause", now, copy.deepcopy(data)))
        if self.fail:
            raise RuntimeError("pause hook failed")
        data["paused_at"] = now

    def on_resume(self, data, now):
        self.events.append(("resume", now, copy.deepcopy(data)))
        if self.fail:
            raise RuntimeError("resume hook failed")
        data["paused_at"] = None


class LifecycleHookEngineTests(unittest.TestCase):
    """state.expire / restore_available_rooms invoke the optional hooks outside workers."""

    def test_state_expire_calls_on_pause_once_for_playing_rooms(self):
        handler = RecordingHookGame()
        state = PlayState()
        room = Room("scope", "origin", "probe", "playing", 100, 200,
                    data={"started_at": 50.0}, last_public="一局", retention=1000)
        state.rooms["scope"] = room
        self.assertEqual(state.expire(201, {"probe": handler}), ["scope"])
        self.assertEqual(room.phase, "paused")
        self.assertEqual(room.data["paused_at"], 201)
        self.assertEqual([event[0] for event in handler.events], ["pause"])
        self.assertEqual(handler.events[0][1], 201)
        self.assertEqual(handler.events[0][2], {"started_at": 50.0})
        # Expiring an already-paused room later never fires on_pause a second time.
        self.assertEqual(state.expire(room.expires + 1, {"probe": handler}), ["scope"])
        self.assertEqual([event[0] for event in handler.events], ["pause"])
        self.assertNotIn("scope", state.rooms)
        self.assertEqual(state.targets["origin"].last_room_id, room.uid)

    def test_state_expire_with_real_minesweeper_handler_freezes_elapsed(self):
        clock = FakeClock(100.0)
        game = MinesweeperGame(clock=clock)
        rng = ProbeRng(seed=21)
        data = game.start({}, rng)
        self.assertFalse(game.advance(data, payload("reveal", 40), rng).finished)
        self.assertEqual(game.public(data)["elapsed"], 0)
        state = PlayState()
        room = Room("scope", "origin", "minesweeper", "playing", 100, 150,
                    data=data, last_public="扫雷进行中", retention=1000)
        state.rooms["scope"] = room
        # Default registry is GAMES, exactly like state tests and old callers use.
        self.assertEqual(state.expire(160.0), ["scope"])
        self.assertEqual(room.phase, "paused")
        self.assertEqual(room.data["paused_at"], 160.0)
        self.assertEqual(game.public(room.data)["elapsed"], 60)
        self.assertEqual(game.public(room.data)["status"], "playing")
        # The round expires after its retention without a second pause hook, and
        # the public elapsed computed from the frozen marker is still 60.
        clock.advance(500.0)
        self.assertEqual(game.public(room.data)["elapsed"], 60)
        self.assertEqual(state.expire(room.expires + 1), ["scope"])
        self.assertNotIn("scope", state.rooms)
        self.assertEqual(state.targets["origin"].last_room_id, room.uid)

    def test_state_expire_tolerates_missing_or_broken_hooks(self):
        # Unknown game id with an empty registry: still pauses.
        state = PlayState()
        unknown = Room("a", "origin", "ghost", "playing", 100, 200, data={"x": 1})
        state.rooms["a"] = unknown
        self.assertEqual(state.expire(201, {}), ["a"])
        self.assertEqual(unknown.phase, "paused")
        # A handler whose hook raises must not stop the room from pausing.
        broken = RecordingHookGame(fail=True)
        other = Room("b", "origin", "probe", "playing", 100, 200, data={"started_at": 50.0})
        state.rooms["b"] = other
        with self.assertLogs("astrbot_plugin_play_together.state", level="WARNING"):
            self.assertEqual(state.expire(202, {"probe": broken}), ["b"])
        self.assertEqual(other.phase, "paused")
        self.assertEqual([event[0] for event in broken.events], ["pause"])
        # A handler without the optional method (old-style object) is skipped.
        class Plain:
            pass
        third = Room("c", "origin", "plain", "playing", 100, 200, data={"x": 2})
        state.rooms["c"] = third
        self.assertEqual(state.expire(203, {"plain": Plain()}), ["c"])
        self.assertEqual(third.phase, "paused")
        self.assertEqual(third.data, {"x": 2})

    def test_restore_available_rooms_calls_on_pause_only_for_playing_rooms(self):
        handler = RecordingHookGame()
        state = PlayState()
        playing = Room("a", "origin", "probe", "playing", 100, 300, data={"started_at": 50.0})
        paused = Room("b", "origin", "probe", "paused", 100, 300,
                      data={"started_at": 50.0, "paused_at": 120.0})
        state.retired_rooms[playing.uid] = playing
        state.retired_rooms[paused.uid] = paused
        state.restore_available_rooms(["probe"], 200, {"probe": handler})
        self.assertIn("a", state.rooms)
        self.assertIn("b", state.rooms)
        self.assertEqual(playing.phase, "paused")
        self.assertEqual(playing.data["paused_at"], 200)
        self.assertEqual(paused.phase, "paused")
        self.assertEqual(paused.data["paused_at"], 120.0)  # first marker preserved
        self.assertEqual([(event[0], event[1]) for event in handler.events], [("pause", 200)])
        self.assertEqual(handler.events[0][2], {"started_at": 50.0})
        # Restoring again is a no-op because both rooms are active now.
        state.restore_available_rooms(["probe"], 210, {"probe": handler})
        self.assertEqual(len(handler.events), 1)
        # Default registry (GAMES) keeps old call sites working with real games.
        clock = FakeClock(100.0)
        game = MinesweeperGame(clock=clock)
        rng = ProbeRng(seed=22)
        data = game.start({}, rng)
        self.assertFalse(game.advance(data, payload("reveal", 40), rng).finished)
        state2 = PlayState()
        retired = Room("m", "origin", "minesweeper", "playing", 100, 300, data=data)
        state2.retired_rooms[retired.uid] = retired
        state2.restore_available_rooms(["minesweeper"], 160.0)
        self.assertIs(state2.rooms["m"], retired)
        self.assertEqual(retired.phase, "paused")
        self.assertEqual(retired.data["paused_at"], 160.0)
        self.assertEqual(game.public(retired.data)["elapsed"], 60)
        # An already-paused retired minesweeper round keeps its earlier marker.
        state3 = PlayState()
        waiting = Room("m2", "origin", "minesweeper", "paused", 100, 300,
                       data={**copy.deepcopy(retired.data), "paused_at": 120.0})
        state3.retired_rooms[waiting.uid] = waiting
        state3.restore_available_rooms(["minesweeper"], 200.0)
        self.assertEqual(waiting.data["paused_at"], 120.0)
        self.assertEqual(game.public(waiting.data)["elapsed"], 20)
        # Broken hooks during restore are tolerated too.
        state4 = PlayState()
        broken = RecordingHookGame(fail=True)
        retired2 = Room("p", "origin", "probe", "playing", 100, 300, data={"started_at": 50.0})
        state4.retired_rooms[retired2.uid] = retired2
        with self.assertLogs("astrbot_plugin_play_together.state", level="WARNING"):
            state4.restore_available_rooms(["probe"], 200, {"probe": broken})
        self.assertEqual(retired2.phase, "paused")
        self.assertEqual([event[0] for event in broken.events], ["pause"])


if __name__ == "__main__":
    unittest.main()
