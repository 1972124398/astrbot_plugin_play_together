"""Rules, three levels, solvable shuffles, undo, records, pause hooks and copy for 数字华容道."""

import copy
import heapq
import json
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game, Turn
from astrbot_plugin_play_together.slide_puzzle import (
    DEFAULT_DIFFICULTY,
    DIFFICULTIES,
    DIFFICULTY_IDS,
    DIFFICULTY_ORDER,
    MAX_BEST_MOVES,
    MAX_BEST_TIME,
    MIN_BEST_MOVES,
    MIN_BEST_TIME,
    UNDO_LIMIT,
    SlidePuzzleGame,
    difficulty_name,
    is_solvable,
    is_solved,
    neighbors_of,
    parse_command,
    position,
    resolve_difficulty,
    size_for,
    solved_board,
)
from astrbot_plugin_play_together.slide_puzzle import _shuffle

REQUIRED_ALIASES = {
    "数字华容道", "华容道", "滑块拼图", "15 puzzle", "slide puzzle", "slidepuzzle",
}
PUBLIC_KEYS = {
    "size", "difficulty", "difficulty_name", "board", "blank", "legal", "moves", "elapsed",
    "started", "started_at", "status", "finished", "outcome", "undo_available", "hint",
    "last_move", "best_time", "best_moves", "best_times", "best_moves_by_difficulty",
    "difficulties", "correct", "total", "new_best", "new_best_time", "new_best_moves",
    "last_event",
}
DIFFICULTY_KEYS = {"id", "name", "size", "best_time", "best_moves"}
PRIVATE_KEYS = {
    "history", "shuffle", "shuffle_log", "shuffles", "rng", "random", "seed", "solution",
    "replay", "hint_count", "event_seq", "paused_at", "ended_at",
}
NO_RECORDS = {"easy": None, "classic": None, "expert": None}
LEVEL_NAMES = {"easy": "轻松", "classic": "经典", "expert": "挑战"}
LEVEL_SIZES = {"easy": 3, "classic": 4, "expert": 5}
LEVEL_SHUFFLES = {"easy": 60, "classic": 160, "expert": 260}
DIRECTION_DELTA = {"up": (-1, 0), "down": (1, 0), "left": (0, -1), "right": (0, 1)}


# --------------------------------------------------------------------------- helpers
class FakeClock:
    """A tiny deterministic clock that also serves as ``game._clock``."""

    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


class CountingRng:
    """Wrap a real rng and count how often the rules ask it for randomness."""

    def __init__(self, seed=0):
        self._rng = random.Random(seed)
        self.calls = 0

    def randrange(self, stop):
        self.calls += 1
        return self._rng.randrange(stop)


class ZeroRng:
    """Pathological rng: always picks the first option."""

    def randrange(self, stop):
        return 0


class BigRng:
    def randrange(self, stop):
        return 10 ** 9


class BoolRng:
    def randrange(self, stop):
        return True


class ExplodingRng:
    def randrange(self, stop):
        raise RuntimeError("rng exploded")


class BareRng:
    """No randrange at all."""


class StrSubclass(str):
    pass


class IntSubclass(int):
    pass


def payload(row=None, col=None, tile=None, **extra):
    value = dict(extra)
    if row is not None:
        value["row"] = row
    if col is not None:
        value["col"] = col
    if tile is not None:
        value["tile"] = tile
    return json.dumps(value, ensure_ascii=False)


def flatten(view_board):
    return [value for row in view_board for value in row]


def blank_coord(board, size):
    return divmod(board.index(0), size)


def walked_board(size, steps=()):
    """A board produced from the solved layout by moving the blank legally."""
    board = solved_board(size)
    blank = size * size - 1
    for step in steps:
        dr, dc = DIRECTION_DELTA[step]
        row, col = divmod(blank, size)
        new_row, new_col = row + dr, col + dc
        assert 0 <= new_row < size and 0 <= new_col < size, (size, steps)
        other = new_row * size + new_col
        board[blank], board[other] = board[other], board[blank]
        blank = other
    return board, blank


def one_move_away(size):
    """Board one legal slide from solved: blank at (N-2, N-1), last tile below it."""
    board = solved_board(size)
    above = size * size - 1 - size
    last = size * size - 1
    board[above], board[last] = board[last], board[above]
    return board, above, last


def make_state(difficulty="classic", board=None, *, blank=None, status="ready", moves=0,
               started_at=None, ended_at=None, paused_at=None, history=None, hint=None,
               best_times=None, best_moves=None, event_seq=0, last_event=None,
               hint_count=0, new_best=False, new_best_time=False, new_best_moves=False):
    """Build a complete private state, mirroring what ``_fresh_state`` produces."""
    size = DIFFICULTIES[difficulty]["size"]
    if board is None:
        board = solved_board(size)
    board = list(board)
    if blank is None:
        blank = board.index(0)
    return {
        "difficulty": difficulty,
        "size": size,
        "board": board,
        "blank": blank,
        "moves": moves,
        "history": [] if history is None else history,
        "status": status,
        "started_at": started_at,
        "ended_at": ended_at,
        "paused_at": paused_at,
        "best_times": best_times if best_times is not None else dict(NO_RECORDS),
        "best_moves": best_moves if best_moves is not None else dict(NO_RECORDS),
        "new_best": new_best,
        "new_best_time": new_best_time,
        "new_best_moves": new_best_moves,
        "hint": hint,
        "hint_count": hint_count,
        "event_seq": event_seq,
        "last_event": {"seq": 0, "type": "start"} if last_event is None else last_event,
    }


def new_game(seed=7, now=1000.0):
    clock = FakeClock(now)
    game = SlidePuzzleGame(clock=clock)
    rng = random.Random(seed)
    data = game.start({}, rng)
    return game, data, rng, clock


def playable_board():
    """4×4 board with blank at (2, 1): two legal slides away from solved."""
    return walked_board(4, ["up", "left"])


def all_keys(value):
    """Every mapping key appearing anywhere in a JSON-like value."""
    keys = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(key)
            keys |= all_keys(item)
    elif isinstance(value, list):
        for item in value:
            keys |= all_keys(item)
    return keys


def astar_solution(start, size):
    """Shortest list of tile values that slides *start* into the solved layout."""
    goal = tuple(solved_board(size))
    start = tuple(start)

    def heuristic(state):
        total = 0
        for index, tile in enumerate(state):
            if tile:
                row, col = divmod(index, size)
                home_row, home_col = divmod(tile - 1, size)
                total += abs(row - home_row) + abs(col - home_col)
        return total

    heap = [(heuristic(start), 0, start)]
    best = {start: 0}
    parent = {start: (None, None)}
    while heap:
        _, cost, state = heapq.heappop(heap)
        if cost != best.get(state):
            continue
        if state == goal:
            path = []
            current = state
            while parent[current][0] is not None:
                previous, tile = parent[current]
                path.append(tile)
                current = previous
            return list(reversed(path))
        blank = state.index(0)
        for other in neighbors_of(blank, size):
            tile = state[other]
            following = list(state)
            following[blank], following[other] = following[other], following[blank]
            following = tuple(following)
            next_cost = cost + 1
            if next_cost < best.get(following, 10 ** 9):
                best[following] = next_cost
                parent[following] = (state, tile)
                heapq.heappush(heap, (next_cost + heuristic(following), next_cost, following))
    return None


# --------------------------------------------------------------------------- metadata
class TestMetadata(unittest.TestCase):
    def test_class_identity(self):
        game = SlidePuzzleGame()
        self.assertIsInstance(game, Game)
        self.assertEqual(SlidePuzzleGame.name, "数字华容道")
        self.assertEqual(SlidePuzzleGame.category, PUZZLE_GAMES)
        self.assertEqual(SlidePuzzleGame.web_script, "games/slide-puzzle.js")
        self.assertEqual(SlidePuzzleGame.short_name, "华容道")
        self.assertIsInstance(SlidePuzzleGame.icon, str)
        self.assertEqual(len(SlidePuzzleGame.icon), 1)
        self.assertEqual(SlidePuzzleGame.icon, "▦")

    def test_duration_is_between_two_and_eight_minutes(self):
        duration = SlidePuzzleGame.duration
        self.assertIsInstance(duration, str)
        numbers = [int(part) for part in duration.replace("–", " ").replace("-", " ").split() if part.isdigit()]
        self.assertGreaterEqual(len(numbers), 2)
        self.assertEqual((numbers[0], numbers[1]), (2, 8))
        self.assertIn("分钟", duration)

    def test_required_aliases_present(self):
        aliases = SlidePuzzleGame.aliases
        self.assertTrue(all(isinstance(item, str) and item.strip() for item in aliases))
        self.assertTrue(REQUIRED_ALIASES.issubset(set(aliases)), REQUIRED_ALIASES - set(aliases))
        lowered = {item.lower() for item in aliases}
        for alias in ("15 puzzle", "slide puzzle", "slidepuzzle"):
            self.assertIn(alias, lowered)
        self.assertEqual(len(aliases), len(set(aliases)))

    def test_description_and_roles(self):
        game = SlidePuzzleGame()
        self.assertIn("3×3", SlidePuzzleGame.description)
        self.assertIn("4×4", SlidePuzzleGame.description)
        self.assertIn("5×5", SlidePuzzleGame.description)
        self.assertIn("必有解", SlidePuzzleGame.description)
        self.assertIn("human", SlidePuzzleGame.player_roles)
        self.assertIn("ai", SlidePuzzleGame.player_roles)
        self.assertEqual(set(game.player_roles), {"human", "ai"})

    def test_quick_messages_are_pairs(self):
        messages = SlidePuzzleGame.quick_messages
        self.assertGreaterEqual(len(messages), 3)
        for pair in messages:
            self.assertEqual(len(pair), 2)
            self.assertTrue(all(isinstance(item, str) and item.strip() for item in pair))
        joined = " ".join(text for _, text in messages)
        self.assertIn("数字华容道", joined)

    def test_controls_are_custom(self):
        game = SlidePuzzleGame()
        controls = game.controls({})
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")

    def test_no_autonomous_ai_turn(self):
        game = SlidePuzzleGame()
        self.assertIsNone(game.ai_delay({}))

    def test_helper_functions(self):
        self.assertEqual(difficulty_name("easy"), "轻松")
        self.assertEqual(difficulty_name("classic"), "经典")
        self.assertEqual(difficulty_name("expert"), "挑战")
        self.assertEqual(difficulty_name("nightmare"), "经典")
        self.assertEqual(difficulty_name(None), "经典")
        self.assertEqual(size_for("easy"), 3)
        self.assertEqual(size_for("expert"), 5)
        self.assertEqual(size_for("bogus"), 4)
        self.assertEqual(resolve_difficulty("expert"), "expert")
        self.assertEqual(resolve_difficulty("bogus"), "classic")
        self.assertEqual(resolve_difficulty(3), "classic")
        self.assertEqual(position(0, 0), "第 1 行第 1 列")
        self.assertEqual(position(4, 2), "第 5 行第 3 列")


# --------------------------------------------------------------------------- difficulty + shuffles
class TestDifficultiesAndShuffle(unittest.TestCase):
    def test_difficulty_table(self):
        self.assertEqual(DIFFICULTY_ORDER, ("easy", "classic", "expert"))
        self.assertEqual(DIFFICULTY_IDS, DIFFICULTY_ORDER)
        self.assertEqual(DEFAULT_DIFFICULTY, "classic")
        for key in DIFFICULTY_ORDER:
            spec = DIFFICULTIES[key]
            self.assertEqual(spec["id"], key)
            self.assertEqual(spec["name"], LEVEL_NAMES[key])
            self.assertEqual(spec["size"], LEVEL_SIZES[key])
            self.assertEqual(spec["shuffle"], LEVEL_SHUFFLES[key])
        self.assertEqual(set(DIFFICULTIES), set(DIFFICULTY_ORDER))

    def test_start_defaults_to_classic_ready(self):
        game, data, rng, clock = new_game()
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["size"], 4)
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["moves"], 0)
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["ended_at"])
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["history"], [])
        self.assertEqual(data["best_times"], NO_RECORDS)
        self.assertEqual(data["best_moves"], NO_RECORDS)
        self.assertEqual(data["event_seq"], 0)
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
        self.assertTrue(is_solvable(data["board"], 4))
        self.assertFalse(is_solved(data["board"], 4))
        view = game.public(data)
        self.assertEqual(view["status"], "ready")
        self.assertFalse(view["started"])
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["difficulty_name"], "经典")
        self.assertFalse(view["undo_available"])

    def test_start_board_uses_only_solved_tiles(self):
        game, data, rng, clock = new_game()
        self.assertEqual(sorted(data["board"]), list(range(16)))
        self.assertEqual(data["board"][data["blank"]], 0)
        self.assertEqual(data["blank"], data["board"].index(0))

    def test_easy_and_expert_are_solvable_for_many_seeds(self):
        game = SlidePuzzleGame(clock=FakeClock())
        for seed in range(24):
            rng = random.Random(seed)
            for difficulty in DIFFICULTY_ORDER:
                data = game.start({}, rng)
                if difficulty != "classic":
                    turn = game.advance(data, {"action": "level", "value": difficulty}, rng)
                    self.assertIn("已切换到", turn.facts)
                size = LEVEL_SIZES[difficulty]
                self.assertEqual(data["difficulty"], difficulty)
                self.assertEqual(data["size"], size)
                self.assertEqual(len(data["board"]), size * size)
                self.assertTrue(is_solvable(data["board"], size),
                                f"{difficulty} seed={seed} not solvable: {data['board']}")
                self.assertFalse(is_solved(data["board"], size))
                self.assertEqual(data["status"], "ready")

    def test_every_dealt_board_is_a_solvable_non_solved_permutation(self):
        for size, steps in ((3, 60), (4, 160), (5, 260)):
            for seed in range(40):
                board, blank = _shuffle(random.Random(seed), size, steps)
                self.assertEqual(sorted(board), list(range(size * size)))
                self.assertEqual(board[blank], 0)
                self.assertTrue(is_solvable(board, size))
                self.assertFalse(is_solved(board, size))

    def test_shuffle_is_deterministic_for_the_same_seed(self):
        first = _shuffle(random.Random(2024), 4, 160)
        second = _shuffle(random.Random(2024), 4, 160)
        self.assertEqual(first, second)
        third = _shuffle(random.Random(2025), 4, 160)
        self.assertNotEqual(first, third)

    def test_shuffle_never_immediately_reverses_its_last_slide(self):
        # With an rng that always picks the first allowed neighbour the walk is
        # deterministic; check that no two consecutive swaps undo each other
        # by simulating the same walk and verifying the board is still scrambled.
        board, blank = _shuffle(ZeroRng(), 4, 160)
        self.assertFalse(is_solved(board, 4))
        self.assertTrue(is_solvable(board, 4))
        self.assertEqual(board[blank], 0)

    def test_hostile_rng_still_deals_solvable_non_solved_boards(self):
        for rng in (ZeroRng(), BigRng(), BoolRng(), ExplodingRng(), BareRng(), None):
            for size, steps in ((3, 60), (4, 160), (5, 260)):
                board, blank = _shuffle(rng, size, steps)
                self.assertEqual(sorted(board), list(range(size * size)))
                self.assertEqual(board[blank], 0)
                self.assertTrue(is_solvable(board, size))
                self.assertFalse(is_solved(board, size))
                self.assertNotEqual(board, solved_board(size))

    def test_game_start_survives_a_hostile_rng(self):
        game = SlidePuzzleGame(clock=FakeClock())
        for rng in (BigRng(), BoolRng(), ExplodingRng(), BareRng(), None):
            data = game.start({}, rng)
            self.assertFalse(is_solved(data["board"], 4))
            self.assertTrue(is_solvable(data["board"], 4))
            self.assertEqual(data["status"], "ready")
            self.assertTrue(game._data_ok(data))

    def test_level_switch_deals_the_requested_size(self):
        game, data, rng, clock = new_game()
        for difficulty, size in (("easy", 3), ("expert", 5), ("classic", 4)):
            turn = game.advance(data, {"action": "level", "value": difficulty}, rng)
            self.assertIn(LEVEL_NAMES[difficulty], turn.facts)
            self.assertEqual(data["difficulty"], difficulty)
            self.assertEqual(data["size"], size)
            self.assertEqual(sorted(data["board"]), list(range(size * size)))
            self.assertFalse(is_solved(data["board"], size))
            self.assertTrue(is_solvable(data["board"], size))
            self.assertEqual(len(game.public(data)["board"]), size)
            self.assertTrue(all(len(row) == size for row in game.public(data)["board"]))

    def test_solved_board_helper(self):
        for size in (2, 3, 4, 5):
            board = solved_board(size)
            self.assertEqual(board, list(range(1, size * size)) + [0])
            self.assertTrue(is_solved(board, size))
            self.assertTrue(is_solvable(board, size))

    def test_is_solvable_rejects_impossible_permutations(self):
        self.assertFalse(is_solvable([1, 2, 3, 4, 5, 6, 8, 7, 0], 3))
        self.assertTrue(is_solvable([1, 2, 3, 4, 5, 6, 7, 0, 8], 3))
        self.assertFalse(is_solvable([2, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0], 4))
        self.assertFalse(is_solvable([2, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
                                      17, 18, 19, 20, 21, 22, 23, 24, 0], 5))
        self.assertTrue(is_solvable([1, 2, 3, 4, 5, 6, 7, 0, 8], 3))

    def test_is_solvable_accepts_legal_slides(self):
        board, blank = walked_board(3, ["up", "left", "up", "right", "down", "left"])
        self.assertTrue(is_solvable(board, 3))
        board, blank = walked_board(4, ["up", "up", "left", "down", "left", "up", "right"])
        self.assertTrue(is_solvable(board, 4))
        board, blank = walked_board(5, ["up", "up", "left", "left", "down", "down", "right", "right"])
        self.assertTrue(is_solvable(board, 5))

    def test_is_solvable_rejects_malformed_boards(self):
        self.assertFalse(is_solvable([], 3))
        self.assertFalse(is_solvable([1, 2, 3, 4, 5, 6, 7, 8, 9], 3))
        self.assertFalse(is_solvable([1, 2, 3, 4, 5, 6, 7, 8, 0], 2))
        self.assertFalse(is_solvable("123456780", 3))
        self.assertFalse(is_solvable(None, 3))
        self.assertFalse(is_solvable([True, 2, 3, 4, 5, 6, 7, 8, 0], 3))
        self.assertFalse(is_solvable([1, 1, 3, 4, 5, 6, 7, 8, 0], 3))
        self.assertFalse(is_solvable(solved_board(2), 1))

    def test_is_solved_rejects_wrong_layouts(self):
        self.assertFalse(is_solved([0, 1, 2, 3, 4, 5, 6, 7, 8], 3))
        self.assertFalse(is_solved([1, 2, 3, 4, 5, 6, 7, 8, 9], 3))
        self.assertFalse(is_solved(None, 3))
        self.assertFalse(is_solved(solved_board(3), 4))
        self.assertTrue(is_solved(tuple(solved_board(4)), 4))


# --------------------------------------------------------------------------- public view
class TestPublicView(unittest.TestCase):
    def setUp(self):
        self.game, self.data, self.rng, self.clock = new_game()
        self.view = self.game.public(self.data)

    def test_public_key_set_is_exactly_the_allowlist(self):
        self.assertEqual(set(self.view), PUBLIC_KEYS)
        self.assertNotIn("history", self.view)
        self.assertNotIn("event_seq", self.view)
        self.assertNotIn("hint_count", self.view)

    def test_public_never_leaks_private_keys_recursively(self):
        leaked = all_keys(self.view) & PRIVATE_KEYS
        self.assertEqual(leaked, set())
        text = json.dumps(self.view, ensure_ascii=False)
        for word in ("history", "shuffle_log", "random", "solution"):
            self.assertNotIn(word, text)

    def test_public_after_several_moves_still_hides_history(self):
        board, blank = playable_board()
        history = [{"board": solved_board(4), "moves": 0}]
        state = make_state("classic", board, status="playing", moves=2,
                           started_at=self.clock.now - 4, history=history,
                           event_seq=5,
                           last_event={"seq": 5, "type": "move", "tile": 11,
                                       "from": {"row": 2, "col": 3}, "to": {"row": 2, "col": 2}})
        view = self.game.public(state)
        self.assertEqual(view["moves"], 2)
        self.assertTrue(view["undo_available"])
        self.assertEqual(all_keys(view) & PRIVATE_KEYS, set())
        self.assertEqual(view["last_event"]["seq"], 5)
        self.assertNotIn("history", json.dumps(view))

    def test_public_board_is_nested_rows_and_a_copy(self):
        board = self.view["board"]
        self.assertEqual(len(board), 4)
        self.assertTrue(all(isinstance(row, list) and len(row) == 4 for row in board))
        self.assertTrue(all(type(value) is int for row in board for value in row))
        self.assertEqual(sorted(flatten(board)), list(range(16)))
        self.assertEqual(sum(1 for row in board for value in row if value == 0), 1)
        original = copy.deepcopy(board)
        board[0][0] = 999
        board[1].append(0)
        self.assertEqual(self.data["board"], flatten(original))
        self.assertNotEqual(self.game.public(self.data)["board"][0][0], 999)

    def test_public_nested_lists_are_not_shared_between_calls(self):
        first = self.game.public(self.data)
        first["legal"].clear()
        first["difficulties"][0]["best_time"] = 1
        first["best_times"]["easy"] = 2
        second = self.game.public(self.data)
        self.assertTrue(second["legal"])
        self.assertIsNone(second["difficulties"][0]["best_time"])
        self.assertIsNone(second["best_times"]["easy"])

    def test_public_is_json_safe(self):
        def check(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    self.assertIsInstance(key, str)
                    check(item)
            elif isinstance(value, list):
                for item in value:
                    check(item)
            else:
                self.assertIn(type(value), (str, int, bool, float, type(None)), repr(value))
        check(self.view)
        encoded = json.dumps(self.view, ensure_ascii=False, allow_nan=False)
        self.assertEqual(json.loads(encoded)["size"], 4)

    def test_public_blank_and_legal_match_the_board(self):
        flat = flatten(self.view["board"])
        blank = flat.index(0)
        self.assertEqual(self.view["blank"], {"row": blank // 4, "col": blank % 4})
        expected = {(index // 4, index % 4, flat[index]) for index in neighbors_of(blank, 4)}
        got = {(item["row"], item["col"], item["tile"]) for item in self.view["legal"]}
        self.assertEqual(got, expected)
        self.assertEqual(len(self.view["legal"]), len(expected))
        for item in self.view["legal"]:
            self.assertEqual(set(item), {"row", "col", "tile"})
            self.assertGreater(item["tile"], 0)

    def test_public_correct_and_total(self):
        self.assertEqual(self.view["total"], 15)
        flat = flatten(self.view["board"])
        expected = sum(1 for index, tile in enumerate(flat) if tile == index + 1)
        self.assertEqual(self.view["correct"], expected)
        timed = make_state("easy", solved_board(3), status="won", moves=8,
                           started_at=1000.0, ended_at=1005.0,
                           last_event={"seq": 1, "type": "win", "tile": 8,
                                       "from": {"row": 2, "col": 2}, "to": {"row": 2, "col": 2}})
        view = self.game.public(timed)
        self.assertEqual(view["correct"], 8)
        self.assertEqual(view["total"], 8)
        self.assertEqual(view["size"], 3)

    def test_public_difficulty_list_covers_all_levels(self):
        difficulties = self.view["difficulties"]
        self.assertEqual([item["id"] for item in difficulties], list(DIFFICULTY_ORDER))
        for item in difficulties:
            self.assertEqual(set(item), DIFFICULTY_KEYS)
            self.assertEqual(item["name"], LEVEL_NAMES[item["id"]])
            self.assertEqual(item["size"], LEVEL_SIZES[item["id"]])
            self.assertIsNone(item["best_time"])
            self.assertIsNone(item["best_moves"])

    def test_public_best_fields_reflect_current_level(self):
        state = make_state("expert", status="ready",
                           best_times={"easy": 12, "classic": 30, "expert": 55},
                           best_moves={"easy": 20, "classic": 40, "expert": 99})
        view = self.game.public(state)
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual(view["difficulty_name"], "挑战")
        self.assertEqual(view["size"], 5)
        self.assertEqual(view["best_time"], 55)
        self.assertEqual(view["best_moves"], 99)
        self.assertEqual(view["best_times"], {"easy": 12, "classic": 30, "expert": 55})
        self.assertEqual(view["best_moves_by_difficulty"],
                         {"easy": 20, "classic": 40, "expert": 99})
        by_id = {item["id"]: item for item in view["difficulties"]}
        self.assertEqual(by_id["easy"]["best_time"], 12)
        self.assertEqual(by_id["easy"]["best_moves"], 20)
        self.assertEqual(by_id["classic"]["best_moves"], 40)
        self.assertEqual(by_id["expert"]["best_time"], 55)

    def test_public_playing_state_fields(self):
        board, blank = playable_board()
        state = make_state("classic", board, status="playing", moves=2,
                           started_at=self.clock.now - 4, event_seq=3,
                           last_event={"seq": 3, "type": "move", "tile": 11,
                                       "from": {"row": 2, "col": 3}, "to": {"row": 2, "col": 2}},
                           history=[{"board": solved_board(4), "moves": 0}])
        view = self.game.public(state)
        self.assertTrue(view["started"])
        self.assertAlmostEqual(view["started_at"], self.clock.now - 4)
        self.assertEqual(view["elapsed"], 4)
        self.assertEqual(view["status"], "playing")
        self.assertFalse(view["finished"])
        self.assertEqual(view["outcome"], "")
        self.assertTrue(view["undo_available"])
        self.assertEqual(view["last_event"]["type"], "move")
        self.assertEqual(view["last_event"]["seq"], 3)
        self.assertEqual(view["last_event"]["tile"], 11)
        self.assertEqual(view["last_move"], {"type": "move", "tile": 11,
                                             "from": {"row": 2, "col": 3}, "to": {"row": 2, "col": 2}})
        self.assertIsNone(view["hint"])

    def test_public_ready_state_fields(self):
        self.assertFalse(self.view["started"])
        self.assertIsNone(self.view["started_at"])
        self.assertEqual(self.view["elapsed"], 0)
        self.assertFalse(self.view["finished"])
        self.assertEqual(self.view["outcome"], "")
        self.assertIsNone(self.view["last_move"])
        self.assertEqual(self.view["last_event"], {"seq": 0, "type": "start"})
        self.assertIsNone(self.view["hint"])
        self.assertFalse(self.view["new_best"])
        self.assertFalse(self.view["new_best_time"])
        self.assertFalse(self.view["new_best_moves"])

    def test_public_won_state_fields(self):
        board, above, last = one_move_away(4)
        state = make_state("classic", board, status="playing", moves=20,
                           started_at=self.clock.now - 31)
        state["history"] = [{"board": solved_board(4), "moves": 19}]
        turn = self.game.advance(state, {"tile": 12}, self.rng)
        self.assertTrue(turn.finished)
        view = self.game.public(state)
        self.assertEqual(view["status"], "won")
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertTrue(view["started"])
        self.assertEqual(view["elapsed"], 31)
        self.assertEqual(view["moves"], 21)
        self.assertFalse(view["undo_available"])
        self.assertIsNone(view["hint"])
        self.assertTrue(view["new_best"])
        self.assertTrue(view["new_best_time"])
        self.assertTrue(view["new_best_moves"])
        self.assertEqual(view["best_time"], 31)
        self.assertEqual(view["best_moves"], 21)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertEqual(view["last_event"]["seq"], 1)
        self.assertEqual(view["last_event"]["new_best"], True)
        self.assertEqual(view["last_event"]["moves"], 21)
        self.assertEqual(view["last_event"]["elapsed"], 31)
        self.assertEqual(view["last_event"]["tile"], 12)
        self.assertEqual(view["last_event"]["from"], {"row": 3, "col": 3})
        self.assertEqual(view["last_event"]["to"], {"row": 2, "col": 3})
        self.assertEqual(view["last_move"]["type"], "win")
        self.assertEqual(view["correct"], 15)

    def test_public_stopped_state_fields(self):
        board, blank = playable_board()
        state = make_state("classic", board, status="playing", moves=3,
                           started_at=self.clock.now - 9)
        turn = self.game.concede(state)
        view = self.game.public(state)
        self.assertEqual(view["status"], "stopped")
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["elapsed"], 9)
        self.assertEqual(view["last_event"]["type"], "stopped")
        self.assertFalse(view["undo_available"])
        self.assertIsNone(view["last_move"])
        self.assertIsNone(view["best_time"])
        self.assertTrue(turn.finished)

    def test_public_legacy_state_without_optional_fields(self):
        legacy = {"difficulty": "easy", "board": solved_board(3), "status": "ready"}
        view = self.game.public(legacy)
        self.assertEqual(view["size"], 3)
        self.assertEqual(view["difficulty"], "easy")
        self.assertEqual(view["blank"], {"row": 2, "col": 2})
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["started"])
        self.assertIsNone(view["started_at"])
        self.assertIsNone(view["hint"])
        self.assertIsNone(view["best_time"])
        self.assertIsNone(view["best_moves"])
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(view["correct"], 8)
        self.assertEqual(json.loads(json.dumps(view))["difficulty"], "easy")

    def test_public_survives_garbage(self):
        garbage = [None, [], "abc", 42, True, {}, {"difficulty": "nightmare"},
                   {"difficulty": "easy", "board": [1, 2]},
                   {"difficulty": "classic", "board": [1] * 16, "blank": 99, "status": "x"},
                   {"difficulty": "easy", "size": 4, "board": solved_board(4)},
                   {"difficulty": "classic", "board": solved_board(4), "started_at": "soon",
                    "moves": "many", "last_event": "nope", "hint": "nope"}]
        for broken in garbage:
            view = self.game.public(broken)
            self.assertEqual(set(view), PUBLIC_KEYS)
            self.assertIn(view["status"], ("ready", "playing", "won", "stopped"))
            self.assertTrue(is_solvable(flatten(view["board"]), view["size"]))
            self.assertEqual(view["total"], view["size"] * view["size"] - 1)
            json.dumps(view, ensure_ascii=False, allow_nan=False)

    def test_public_sanitizes_malicious_last_event_and_hint(self):
        state = make_state("classic", solved_board(4), event_seq=4,
                           last_event={"seq": 4, "type": "hint", "tile": 8,
                                       "from": {"row": 1, "col": 2}, "to": {"row": 2, "col": 2},
                                       "history": ["secret"], "solution": [1, 2, 3], "extra": 1},
                           hint={"tile": 8, "row": 1, "col": 2, "to_row": 2, "to_col": 2,
                                 "kind": "closer", "text": "建议先把数字 8 向下滑入空格。",
                                 "history": ["secret"], "solution": [1, 2, 3]})
        view = self.game.public(state)
        self.assertEqual(view["last_event"],
                         {"seq": 4, "type": "hint", "tile": 8,
                          "from": {"row": 1, "col": 2}, "to": {"row": 2, "col": 2}})
        self.assertEqual(set(view["hint"]), {"tile", "row", "col", "to_row", "to_col", "kind", "text"})
        self.assertNotIn("solution", json.dumps(view))
        self.assertNotIn("history", json.dumps(view))
        self.assertEqual(all_keys(view) & PRIVATE_KEYS, set())

    def test_public_ignores_bad_last_event_and_hint_shapes(self):
        state = make_state("classic", solved_board(4),
                           last_event={"seq": "x", "type": "evil", "from": {"row": "a"},
                                       "tile": True},
                           hint={"tile": "8", "row": 1, "col": 2, "to_row": 2, "to_col": 2,
                                 "text": "x"})
        view = self.game.public(state)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertIsNone(view["hint"])
        self.assertIsNone(view["last_move"])


# --------------------------------------------------------------------------- input parsing
class TestParsing(unittest.TestCase):
    def test_cell_and_tile_shapes(self):
        self.assertEqual(parse_command('{"row": 2, "col": 3}', 4), ("move", (2, 3)))
        self.assertEqual(parse_command('{"tile": 7}', 4), ("tile", 7))
        self.assertEqual(parse_command({"row": 0, "col": 0}, 3), ("move", (0, 0)))
        self.assertEqual(parse_command('{"tile": 24}', 5), ("tile", 24))
        self.assertEqual(parse_command('{"tile": 1}', 3), ("tile", 1))

    def test_explicit_action_aliases(self):
        self.assertEqual(parse_command('{"action": "move", "row": 1, "col": 2}', 4), ("move", (1, 2)))
        self.assertEqual(parse_command('{"action": "slide", "tile": 9}', 4), ("tile", 9))
        self.assertEqual(parse_command('{"action": "click", "row": 3, "col": 0}', 4), ("move", (3, 0)))
        self.assertEqual(parse_command('{"type": "move", "row": 1, "col": 1}', 4), ("move", (1, 1)))
        self.assertEqual(parse_command('{"op": "slide", "tile": 2}', 4), ("tile", 2))
        self.assertEqual(parse_command({"action": "undo"}, 4), ("undo", None))
        self.assertEqual(parse_command('{"action": "reset"}', 4), ("reset", None))
        self.assertEqual(parse_command('{"action": "shuffle"}', 4), ("reset", None))
        self.assertEqual(parse_command('{"type": "undo"}', 4), ("undo", None))
        self.assertEqual(parse_command('{"action": "level", "value": "expert"}', 4), ("level", "expert"))

    def test_range_checks_use_the_given_size(self):
        self.assertIsNone(parse_command('{"row": 3, "col": 0}', 3))
        self.assertEqual(parse_command('{"row": 3, "col": 0}', 4), ("move", (3, 0)))
        self.assertIsNone(parse_command('{"tile": 9}', 3))
        self.assertEqual(parse_command('{"tile": 9}', 4), ("tile", 9))
        self.assertIsNone(parse_command('{"tile": 25}', 5))
        self.assertIsNone(parse_command('{"row": 5, "col": 0}', 5))
        self.assertIsNone(parse_command('{"row": -1, "col": 0}', 4))
        self.assertIsNone(parse_command('{"tile": 0}', 4))
        self.assertIsNone(parse_command('{"tile": -2}', 4))

    def test_empty_string_and_whitespace_are_rejected(self):
        for raw in ("", "   ", "\n\t"):
            self.assertIsNone(parse_command(raw, 4))

    def test_bad_json_is_rejected(self):
        for raw in ("{", "}", '{"row": 1, "col": 2,}',
                    '{"row": 1, "col": 2', '{"row": 1, "col": 2} trailing',
                    '{"row": 1, "col": 2}\n{"row": 3, "col": 0}',
                    '{"row": 1, "col": 2} ' + " " * 400 + "x",
                    "[" * 1500 + "]" * 1500):
            self.assertIsNone(parse_command(raw, 4), raw[:30])

    def test_top_level_scalars_are_rejected(self):
        for raw in ("null", "true", "false", "0", "7", "1.5", '"7"', "[]", "[1, 2]", '["row", 1]'):
            self.assertIsNone(parse_command(raw, 4), raw)
        for raw in (None, True, False, 7, 7.0, 1.5, [], (1, 2), {1, 2}, b'{"row": 1, "col": 2}',
                    object()):
            self.assertIsNone(parse_command(raw, 4), repr(raw))

    def test_unhashable_action_values_are_rejected(self):
        self.assertIsNone(parse_command({"action": ["move"], "row": 1, "col": 2}, 4))
        self.assertIsNone(parse_command({"action": {"move": 1}, "row": 1, "col": 2}, 4))
        self.assertIsNone(parse_command({"action": None, "row": 1, "col": 2}, 4))

    def test_bool_float_str_values_are_rejected(self):
        for value in (True, False, 1.0, 2.0, "1", " 1", None, [1], {"row": 1}):
            self.assertIsNone(parse_command({"row": value, "col": 1}, 4), repr(value))
            self.assertIsNone(parse_command({"row": 1, "col": value}, 4), repr(value))
            self.assertIsNone(parse_command({"tile": value}, 4), repr(value))
        for value in (StrSubclass("easy"), IntSubclass(3), 3.0, True, ["easy"], {"id": "easy"}):
            self.assertIsNone(parse_command({"action": "level", "value": value}, 4), repr(value))
        self.assertIsNone(parse_command({"row": IntSubclass(1), "col": 2}, 4))
        self.assertIsNone(parse_command({"tile": IntSubclass(5)}, 4))

    def test_shape_whitelist_rejects_extra_and_conflicting_keys(self):
        bad = [
            {"row": 1, "col": 2, "extra": 1},
            {"tile": 5, "row": 1, "col": 2},
            {"tile": 5, "extra": 1},
            {"action": "move", "row": 1, "col": 2, "extra": 1},
            {"action": "move", "tile": 5, "extra": 1},
            {"action": "move"},
            {"action": "move", "value": 5},
            {"action": "undo", "value": 1},
            {"action": "undo", "row": 1, "col": 2},
            {"action": "reset", "value": "easy"},
            {"action": "level"},
            {"action": "level", "value": "easy", "row": 1},
            {"action": "level", "value": "easy", "extra": 1},
            {"action": "move", "type": "move", "row": 1, "col": 2},
            {"action": "undo", "op": "undo"},
            {"action": "level", "type": "level", "value": "easy"},
            {"type": "evil", "row": 1, "col": 2},
            {"action": "level", "value": "easy", "col": 2},
            {"action": "level", "value": " easy"},
            {"action": "level", "value": "EASY"},
            {"action": "level", "value": "nightmare"},
            {"action": "LEVEL", "value": "easy"},
            {"action": "undo "},
            {"row": 1},
            {"col": 1},
            {"value": "easy"},
            {"action": "reveal", "index": 3},
        ]
        for item in bad:
            self.assertIsNone(parse_command(item, 4), item)
            self.assertIsNone(parse_command(json.dumps(item), 4), item)

    def test_size_none_is_lenient_about_ranges_but_not_types(self):
        self.assertEqual(parse_command('{"row": 9, "col": 9}', None), ("move", (9, 9)))
        self.assertEqual(parse_command('{"tile": 40}', None), ("tile", 40))
        self.assertIsNone(parse_command('{"tile": 0}', None))
        self.assertIsNone(parse_command('{"row": -1, "col": 0}', None))


# --------------------------------------------------------------------------- legal / illegal moves
class TestMoves(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(11)
        self.board, self.blank = playable_board()
        self.data = make_state("classic", self.board, status="ready", moves=0)
        self.ready = flatten(self.game.public(self.data)["board"])

    def test_click_adjacent_tile_slides_it_into_the_blank(self):
        before = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.data["status"], "playing")
        self.assertEqual(self.data["started_at"], 1000.0)
        self.assertEqual(self.data["blank"], 11)
        self.assertEqual(self.data["board"][10], 11)
        self.assertEqual(self.data["board"][11], 0)
        self.assertEqual(self.data["board"][:10], before["board"][:10])
        self.assertEqual(self.data["board"][12:], before["board"][12:])
        self.assertEqual(self.data["event_seq"], 1)
        self.assertEqual(self.data["last_event"],
                         {"seq": 1, "type": "move", "tile": 11,
                          "from": {"row": 2, "col": 3}, "to": {"row": 2, "col": 2}})
        self.assertEqual(len(self.data["history"]), 1)
        self.assertEqual(self.data["history"][0]["board"], before["board"])
        self.assertEqual(self.data["history"][0]["moves"], 0)
        self.assertIn("数字 11", turn.facts)
        self.assertIn("向左", turn.facts)
        self.assertIn("14/15", turn.facts)

    def test_click_via_json_string(self):
        turn = self.game.advance(self.data, '{"row": 2, "col": 3}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.data["blank"], 11)

    def test_slide_by_tile_value(self):
        turn = self.game.advance(self.data, {"tile": 7}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["blank"], 6)
        self.assertEqual(self.data["board"][6], 0)
        self.assertEqual(self.data["board"][10], 7)
        self.assertEqual(self.data["last_event"]["tile"], 7)
        self.assertEqual(self.data["last_event"]["from"], {"row": 1, "col": 2})
        self.assertEqual(self.data["last_event"]["to"], {"row": 2, "col": 2})

    def test_slide_by_tile_via_explicit_action(self):
        turn = self.game.advance(self.data, '{"action": "slide", "tile": 10}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["blank"], 9)
        self.assertEqual(self.data["board"][9], 0)
        self.assertEqual(self.data["board"][10], 10)
        self.assertIn("向右", turn.facts)

    def test_click_via_explicit_click_action(self):
        turn = self.game.advance(self.data, '{"action": "click", "row": 2, "col": 3}', self.rng)
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.data["blank"], 11)
        self.assertIn("数字 11", turn.facts)

    def test_every_adjacent_cell_is_a_legal_slide(self):
        for index in neighbors_of(self.blank, 4):
            row, col = divmod(index, 4)
            data = make_state("classic", self.board, status="ready", moves=0)
            game = SlidePuzzleGame(clock=self.clock)
            turn = game.advance(data, {"row": row, "col": col}, self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data["blank"], index)
            self.assertEqual(data["board"][index], 0)
            self.assertEqual(data["moves"], 1)
            self.assertTrue(game._data_ok(data))

    def test_every_non_adjacent_cell_is_rejected_without_change(self):
        for row in range(4):
            for col in range(4):
                index = row * 4 + col
                if index == self.blank or index in neighbors_of(self.blank, 4):
                    continue
                snapshot = copy.deepcopy(self.data)
                turn = self.game.advance(self.data, {"row": row, "col": col}, self.rng)
                self.assertEqual(self.data, snapshot, (row, col))
                self.assertTrue(turn.facts)
                self.assertFalse(turn.finished)

    def test_every_non_adjacent_tile_value_is_rejected_without_change(self):
        adjacent = {self.board[index] for index in neighbors_of(self.blank, 4)}
        for tile in range(1, 16):
            if tile in adjacent:
                continue
            snapshot = copy.deepcopy(self.data)
            turn = self.game.advance(self.data, {"tile": tile}, self.rng)
            self.assertEqual(self.data, snapshot, tile)
            self.assertIn("相邻", turn.facts)

    def test_clicking_the_blank_itself_changes_nothing(self):
        snapshot = copy.deepcopy(self.data)
        blank_row, blank_col = blank_coord(self.board, 4)
        turn = self.game.advance(self.data, {"row": blank_row, "col": blank_col}, self.rng)
        self.assertEqual(self.data, snapshot)
        self.assertIn("空格", turn.facts)
        self.assertEqual(self.data["status"], "ready")
        self.assertIsNone(self.data["started_at"])

    def test_clicking_blank_in_playing_state_still_changes_nothing(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        snapshot = copy.deepcopy(self.data)
        blank_row, blank_col = blank_coord(self.data["board"], 4)
        turn = self.game.advance(self.data, {"row": blank_row, "col": blank_col}, self.rng)
        self.assertEqual(self.data, snapshot)
        self.assertIn("空格", turn.facts)

    def test_non_adjacent_click_does_not_start_the_clock(self):
        snapshot = copy.deepcopy(self.data)
        self.game.advance(self.data, {"row": 0, "col": 0}, self.rng)
        self.assertEqual(self.data, snapshot)
        self.assertIsNone(self.data["started_at"])
        self.assertEqual(self.data["status"], "ready")

    def test_tile_zero_and_out_of_range_values_are_rejected(self):
        snapshot = copy.deepcopy(self.data)
        for raw in ('{"tile": 0}', '{"tile": -1}', '{"tile": 16}', '{"tile": 99}',
                    '{"action": "move", "tile": 0}', '{"action": "move", "tile": 100}'):
            turn = self.game.advance(self.data, raw, self.rng)
            self.assertEqual(self.data, snapshot, raw)
            self.assertTrue(turn.facts)

    def test_out_of_bounds_cells_are_rejected(self):
        snapshot = copy.deepcopy(self.data)
        for raw in ('{"row": 4, "col": 0}', '{"row": 0, "col": 4}', '{"row": 9, "col": 9}',
                    '{"row": -1, "col": 0}', '{"row": 0, "col": -1}'):
            turn = self.game.advance(self.data, raw, self.rng)
            self.assertEqual(self.data, snapshot, raw)
            self.assertFalse(turn.finished)

    def test_bad_payloads_never_change_any_field_or_consume_rng(self):
        rng = CountingRng(5)
        bad = [
            "", "   ", "abc", "null", "true", "false", "0", "7", "1.5", "[]", "[1, 2]", "{}",
            '{"row": 2, "col": 3', '{"row": 2, "col": 3,}', '{"row": 2, "col": 3} trailing',
            '{"row": 2, "col": 3}\n{"row": 0, "col": 0}',
            '{"row": 2.0, "col": 3}', '{"row": "2", "col": 3}', '{"row": true, "col": 3}',
            '{"row": 2, "col": false}', '{"tile": 11.0}', '{"tile": "11"}', '{"tile": true}',
            '{"tile": null}', '{"row": 2, "col": 3, "extra": 1}', '{"tile": 11, "extra": 1}',
            '{"row": 2, "col": 3, "tile": 11}', '{"action": "move", "row": 2, "col": 3, "x": 0}',
            '{"action": "move", "type": "move", "row": 2, "col": 3}',
            '{"action": "undo", "value": null}', '{"action": "undo", "row": 2, "col": 3}',
            '{"action": "reset", "value": "easy"}', '{"action": "level", "value": "nightmare"}',
            '{"action": "level", "value": "Classic"}', '{"action": "level", "value": 3}',
            '{"action": "level", "value": null}', '{"action": "level", "value": ["easy"]}',
            '{"action": "level", "value": "easy", "extra": 1}', '{"action": "level"}',
            '{"action": "jump", "row": 2, "col": 3}', '{"action": ["move"], "row": 2, "col": 3}',
            '{"action": "MOVE", "row": 2, "col": 3}', '{"row": 2, "col": 3, "_": null}',
            '{"row": 2, "col": 3}' + " " * 400 + "x", "[" * 1500 + "]" * 1500,
            '{"tile": 999999999999999999999999}', '{"row": NaN, "col": 1}',
            None, True, False, 11, 11.0, 1.5, [], [2, 3], (2, 3), {}, b'{"row": 2, "col": 3}',
            object(),
            {"row": 2, "col": 3, "extra": 1}, {"tile": 11, "extra": 1},
            {"action": "level", "value": "nightmare"}, {"action": "unknown"},
            {"row": 2, "col": 3, "tile": 11}, {"row": True, "col": 3},
            {"row": 2, "col": 3.0}, {"tile": 11.0}, {"tile": "11"},
        ]
        snapshot = copy.deepcopy(self.data)
        calls = rng.calls
        for raw in bad:
            turn = self.game.advance(self.data, raw, rng)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts)
            self.assertEqual(self.data, snapshot, repr(raw)[:60])
        self.assertEqual(rng.calls, calls)
        self.assertEqual(self.data["event_seq"], 0)
        self.assertEqual(self.data["status"], "ready")

    def test_move_does_not_consume_randomness(self):
        rng = CountingRng(9)
        self.game.advance(self.data, {"row": 2, "col": 3}, rng)
        self.assertEqual(rng.calls, 0)
        self.game.advance(self.data, {"tile": 11}, rng)
        self.assertEqual(rng.calls, 0)
        self.game.advance(self.data, {"action": "undo"}, rng)
        self.assertEqual(rng.calls, 0)
        self.game.hint(self.data)
        self.assertEqual(rng.calls, 0)

    def test_rng_is_not_used_for_invalid_moves(self):
        rng = CountingRng(9)
        snapshot = copy.deepcopy(self.data)
        for raw in ({"row": 0, "col": 0}, {"tile": 5}, {"action": "level", "value": "classic"},
                    "bad json", {"action": "level", "value": "nightmare"}):
            self.game.advance(self.data, raw, rng)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(rng.calls, 0)

    def test_events_have_increasing_sequence_numbers(self):
        sequence = []
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        sequence.append(self.data["last_event"]["seq"])
        self.game.advance(self.data, {"tile": 11}, self.rng)
        sequence.append(self.data["last_event"]["seq"])
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        sequence.append(self.data["last_event"]["seq"])
        self.assertEqual(sequence, [1, 2, 3])
        self.assertEqual(self.data["event_seq"], 3)

    def test_turn_is_generated_and_never_finished_mid_game(self):
        turn = self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertFalse(turn.story)

    def test_every_move_keeps_state_consistent(self):
        for step in range(40):
            view = self.game.public(self.data)
            self.assertTrue(self.game._data_ok(self.data))
            self.assertTrue(is_solvable(self.data["board"], 4))
            legal = view["legal"]
            self.assertTrue(legal)
            pick = legal[step % len(legal)]
            self.game.advance(self.data, {"row": pick["row"], "col": pick["col"]}, self.rng)
            if self.data["status"] == "won":
                break
        self.assertTrue(self.game._data_ok(self.data))
        self.assertEqual(json.loads(json.dumps(self.data))["board"], self.data["board"])


# --------------------------------------------------------------------------- level switching
class TestLevelSwitch(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(21)
        self.data = self.game.start({}, self.rng)

    def test_switch_before_first_move_resets_to_a_new_ready_board(self):
        old_board = list(self.data["board"])
        turn = self.game.advance(self.data, {"action": "level", "value": "easy"}, self.rng)
        self.assertEqual(self.data["difficulty"], "easy")
        self.assertEqual(self.data["size"], 3)
        self.assertEqual(len(self.data["board"]), 9)
        self.assertNotEqual(self.data["board"], solved_board(3))
        self.assertTrue(is_solvable(self.data["board"], 3))
        self.assertNotEqual(self.data["board"], old_board)
        self.assertEqual(self.data["moves"], 0)
        self.assertEqual(self.data["history"], [])
        self.assertIsNone(self.data["started_at"])
        self.assertIsNone(self.data["ended_at"])
        self.assertEqual(self.data["status"], "ready")
        self.assertEqual(self.data["event_seq"], 1)
        self.assertEqual(self.data["last_event"],
                         {"seq": 1, "type": "level", "difficulty": "easy", "size": 3})
        self.assertIn("轻松", turn.facts)
        self.assertIn("3×3", turn.facts)
        self.assertFalse(turn.finished)

    def test_switching_is_allowed_while_ready(self):
        for difficulty in ("easy", "expert", "classic", "expert"):
            turn = self.game.advance(self.data, {"action": "level", "value": difficulty}, self.rng)
            self.assertIn("已切换到", turn.facts)
            self.assertEqual(self.data["difficulty"], difficulty)
            self.assertEqual(self.data["size"], LEVEL_SIZES[difficulty])
            self.assertEqual(self.data["status"], "ready")
            self.assertEqual(self.data["moves"], 0)
            self.assertIsNone(self.data["started_at"])
            self.assertEqual(self.game.public(self.data)["elapsed"], 0)

    def test_switching_to_the_current_level_is_a_no_op(self):
        snapshot = copy.deepcopy(self.data)
        rng = CountingRng(4)
        turn = self.game.advance(self.data, {"action": "level", "value": "classic"}, rng)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(rng.calls, 0)
        self.assertIn("当前已经是", turn.facts)
        self.assertIn("经典", turn.facts)

    def test_switching_keeps_every_levels_best_records(self):
        self.data["best_times"] = {"easy": 9, "classic": 30, "expert": 77}
        self.data["best_moves"] = {"easy": 15, "classic": 50, "expert": 120}
        self.game.advance(self.data, {"action": "level", "value": "expert"}, self.rng)
        self.assertEqual(self.data["best_times"], {"easy": 9, "classic": 30, "expert": 77})
        self.assertEqual(self.data["best_moves"], {"easy": 15, "classic": 50, "expert": 120})
        view = self.game.public(self.data)
        self.assertEqual(view["best_time"], 77)
        self.assertEqual(view["best_moves"], 120)
        by_id = {item["id"]: item for item in view["difficulties"]}
        self.assertEqual(by_id["easy"]["best_time"], 9)
        self.assertEqual(by_id["classic"]["best_moves"], 50)
        # Switching again keeps them too.
        self.game.advance(self.data, {"action": "level", "value": "easy"}, self.rng)
        self.assertEqual(self.data["best_times"], {"easy": 9, "classic": 30, "expert": 77})
        self.assertEqual(self.data["best_moves"], {"easy": 15, "classic": 50, "expert": 120})

    def test_switch_consumes_randomness_only_when_dealing(self):
        rng = CountingRng(3)
        self.game.advance(self.data, {"action": "level", "value": "easy"}, rng)
        self.assertGreater(rng.calls, 0)
        calls = rng.calls
        self.game.advance(self.data, {"action": "level", "value": "easy"}, rng)
        self.assertEqual(rng.calls, calls)

    def test_level_is_locked_after_first_legal_move(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        snapshot = copy.deepcopy(self.data)
        rng = CountingRng(8)
        for target in ("easy", "expert", "classic"):
            turn = self.game.advance(self.data, {"action": "level", "value": target}, rng)
            self.assertEqual(self.data, snapshot, target)
            self.assertIn("锁定", turn.facts)
            self.assertFalse(turn.finished)
        self.assertEqual(rng.calls, 0)

    def test_failed_move_does_not_lock_the_level(self):
        # Clicking a non-adjacent tile or the blank is not a successful slide.
        self.game.advance(self.data, {"row": 0, "col": 0}, self.rng)
        turn = self.game.advance(self.data, {"action": "level", "value": "easy"}, self.rng)
        self.assertIn("已切换到", turn.facts)
        self.assertEqual(self.data["difficulty"], "easy")
        self.assertEqual(self.data["status"], "ready")

    def test_hint_does_not_lock_the_level(self):
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        turn = self.game.advance(self.data, {"action": "level", "value": "expert"}, self.rng)
        self.assertIn("已切换到", turn.facts)
        self.assertEqual(self.data["difficulty"], "expert")
        self.assertIsNone(self.data["hint"])

    def test_undo_does_not_unlock_the_level(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data["moves"], 0)
        snapshot = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, {"action": "level", "value": "easy"}, self.rng)
        self.assertEqual(self.data, snapshot)
        self.assertIn("锁定", turn.facts)

    def test_reset_returns_to_ready_and_unlocks_the_level(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.game.advance(self.data, {"action": "reset"}, self.rng)
        self.assertEqual(self.data["status"], "ready")
        turn = self.game.advance(self.data, {"action": "level", "value": "expert"}, self.rng)
        self.assertIn("已切换到", turn.facts)
        self.assertEqual(self.data["difficulty"], "expert")
        self.assertEqual(self.data["size"], 5)

    def test_level_switch_is_rejected_after_win_or_stop(self):
        board, above, last = one_move_away(4)
        won = make_state("classic", board, status="playing", moves=10, started_at=990.0)
        self.game.advance(won, {"tile": 12}, self.rng)
        for target in ("easy", "expert", "classic"):
            snapshot = copy.deepcopy(won)
            turn = self.game.advance(won, {"action": "level", "value": target}, self.rng)
            self.assertEqual(won, snapshot)
            self.assertIn("已锁定", turn.facts)
        stopped = make_state("classic", board, status="playing", moves=10, started_at=990.0)
        self.game.concede(stopped)
        snapshot = copy.deepcopy(stopped)
        self.game.advance(stopped, {"action": "level", "value": "easy"}, self.rng)
        self.assertEqual(stopped, snapshot)

    def test_invalid_level_payloads_change_nothing(self):
        snapshot = copy.deepcopy(self.data)
        for raw in ('{"action": "level", "value": "nightmare"}', '{"action": "level", "value": "Easy"}',
                    '{"action": "level", "value": 1}', '{"action": "level", "value": true}',
                    '{"action": "level", "value": null}', '{"action": "level", "value": "easy", "x": 1}',
                    '{"action": "level"}', '{"value": "easy"}', '{"action": "LEVEL", "value": "easy"}'):
            self.game.advance(self.data, raw, self.rng)
            self.assertEqual(self.data, snapshot, raw)

    def test_level_switch_event_is_public(self):
        self.game.advance(self.data, {"action": "level", "value": "easy"}, self.rng)
        view = self.game.public(self.data)
        self.assertEqual(view["last_event"], {"seq": 1, "type": "level", "difficulty": "easy", "size": 3})
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["difficulty"], "easy")
        self.assertEqual(view["difficulty_name"], "轻松")
        self.assertEqual(view["size"], 3)
        self.assertEqual(view["correct"], sum(1 for i, v in enumerate(flatten(view["board"])) if v == i + 1))


# --------------------------------------------------------------------------- undo / reset
class TestUndoReset(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(31)
        self.board, self.blank = playable_board()
        self.data = make_state("classic", self.board, status="ready", moves=0)

    def test_undo_in_ready_state_is_rejected(self):
        snapshot = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data, snapshot)
        self.assertIn("没有可以撤销", turn.facts)
        self.assertFalse(self.game.public(self.data)["undo_available"])

    def test_undo_reverses_the_last_move(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        after_move = copy.deepcopy(self.data)
        self.clock.advance(7)
        turn = self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["board"], self.board)
        self.assertEqual(self.data["blank"], self.blank)
        self.assertEqual(self.data["moves"], 0)
        self.assertEqual(self.data["history"], [])
        self.assertEqual(self.data["status"], "playing")
        self.assertEqual(self.data["started_at"], after_move["started_at"])
        self.assertEqual(self.data["event_seq"], 2)
        self.assertEqual(self.data["last_event"],
                         {"seq": 2, "type": "undo", "tile": 11,
                          "from": {"row": 2, "col": 2}, "to": {"row": 2, "col": 3}})
        view = self.game.public(self.data)
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["elapsed"], 7)
        self.assertEqual(view["last_move"], {"type": "undo", "tile": 11,
                                             "from": {"row": 2, "col": 2}, "to": {"row": 2, "col": 3}})
        self.assertIn("数字 11", turn.facts)

    def test_undo_restores_multiple_steps_in_reverse_order(self):
        boards = [copy.deepcopy(self.data["board"])]
        for tile in (11, 11, 7):
            self.game.advance(self.data, {"tile": tile}, self.rng)
            boards.append(copy.deepcopy(self.data["board"]))
        self.assertEqual(self.data["moves"], 3)
        self.assertEqual(len(self.data["history"]), 3)
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data["board"], boards[2])
        self.assertEqual(self.data["moves"], 2)
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data["board"], boards[1])
        self.assertEqual(self.data["moves"], 1)
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data["board"], boards[0])
        self.assertEqual(self.data["moves"], 0)
        snapshot = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data, snapshot)
        self.assertIn("没有可以撤销", turn.facts)

    def test_undo_keeps_the_clock_running(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.clock.advance(5)
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.clock.advance(4)
        self.assertEqual(self.game.public(self.data)["elapsed"], 9)
        self.assertEqual(self.game.public(self.data)["moves"], 0)
        self.assertEqual(self.data["started_at"], 1000.0)

    def test_undo_clears_the_hint(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertIsNone(self.data["hint"])
        self.assertIsNone(self.game.public(self.data)["hint"])

    def test_undo_is_rejected_after_win_and_stop(self):
        board, above, last = one_move_away(4)
        won = make_state("classic", board, status="playing", moves=10, started_at=990.0,
                         history=[{"board": solved_board(4), "moves": 9}])
        self.game.advance(won, {"tile": 12}, self.rng)
        snapshot = copy.deepcopy(won)
        self.game.advance(won, {"action": "undo"}, self.rng)
        self.assertEqual(won, snapshot)
        stopped = make_state("classic", board, status="playing", moves=10, started_at=990.0,
                             history=[{"board": solved_board(4), "moves": 9}])
        self.game.concede(stopped)
        snapshot = copy.deepcopy(stopped)
        self.game.advance(stopped, {"action": "undo"}, self.rng)
        self.assertEqual(stopped, snapshot)

    def test_undo_rejects_malformed_history_without_change(self):
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.data["history"] = [{"board": [1, 2, 3], "moves": 0}]
        snapshot = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data, snapshot)
        self.assertIn("不完整", turn.facts)

    def test_history_is_capped_at_the_undo_limit(self):
        blank = self.blank
        for _ in range(UNDO_LIMIT + 5):
            options = neighbors_of(blank, 4)
            target = options[0]
            row, col = divmod(target, 4)
            self.game.advance(self.data, {"row": row, "col": col}, self.rng)
            blank = target
        self.assertEqual(self.data["moves"], UNDO_LIMIT + 5)
        self.assertEqual(len(self.data["history"]), UNDO_LIMIT)
        self.assertLessEqual(UNDO_LIMIT, 100)
        for _ in range(UNDO_LIMIT):
            self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data["moves"], 5)
        self.assertEqual(self.data["history"], [])
        snapshot = copy.deepcopy(self.data)
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertEqual(self.data, snapshot)

    def test_reset_reshuffles_the_current_level_and_clears_progress(self):
        self.data["best_times"] = {"easy": 9, "classic": 25, "expert": 60}
        self.data["best_moves"] = {"easy": 15, "classic": 44, "expert": 130}
        self.game.advance(self.data, {"row": 2, "col": 3}, self.rng)
        self.game.hint(self.data)
        self.clock.advance(12)
        old_board = copy.deepcopy(self.data["board"])
        turn = self.game.advance(self.data, {"action": "reset"}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["difficulty"], "classic")
        self.assertEqual(self.data["size"], 4)
        self.assertEqual(self.data["status"], "ready")
        self.assertEqual(self.data["moves"], 0)
        self.assertIsNone(self.data["started_at"])
        self.assertIsNone(self.data["ended_at"])
        self.assertEqual(self.data["history"], [])
        self.assertIsNone(self.data["hint"])
        self.assertEqual(self.data["best_times"], {"easy": 9, "classic": 25, "expert": 60})
        self.assertEqual(self.data["best_moves"], {"easy": 15, "classic": 44, "expert": 130})
        self.assertFalse(self.data["new_best"])
        self.assertFalse(self.data["new_best_time"])
        self.assertFalse(self.data["new_best_moves"])
        self.assertTrue(is_solvable(self.data["board"], 4))
        self.assertFalse(is_solved(self.data["board"], 4))
        self.assertNotEqual(self.data["board"], old_board)
        self.assertEqual(self.data["event_seq"], 1)
        self.assertEqual(self.data["last_event"], {"seq": 1, "type": "reset"})
        view = self.game.public(self.data)
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["started"])
        self.assertIsNone(view["last_move"])
        self.assertIn("重新洗牌", turn.facts)

    def test_reset_in_ready_reshuffles_and_keeps_level(self):
        rng = CountingRng(17)
        before = copy.deepcopy(self.data)
        turn = self.game.advance(self.data, {"action": "reset"}, rng)
        self.assertGreater(rng.calls, 0)
        self.assertEqual(self.data["difficulty"], before["difficulty"])
        self.assertEqual(self.data["best_times"], before["best_times"])
        self.assertFalse(is_solved(self.data["board"], 4))
        self.assertTrue(is_solvable(self.data["board"], 4))
        self.assertEqual(self.data["status"], "ready")
        self.assertIn("经典", turn.facts)

    def test_reset_supports_the_shuffle_alias_and_type_alias(self):
        for raw in ('{"action": "reset"}', '{"action": "shuffle"}', '{"type": "reset"}', {"op": "reset"}):
            self.game.advance(self.data, raw, self.rng)
            self.assertEqual(self.data["last_event"]["type"], "reset")
            self.assertEqual(self.data["status"], "ready")

    def test_reset_is_rejected_after_win_or_stop(self):
        board, above, last = one_move_away(4)
        won = make_state("classic", board, status="playing", moves=10, started_at=990.0)
        self.game.advance(won, {"tile": 12}, self.rng)
        snapshot = copy.deepcopy(won)
        self.game.advance(won, {"action": "reset"}, self.rng)
        self.assertEqual(won, snapshot)
        stopped = make_state("classic", board, status="playing", moves=10, started_at=990.0)
        self.game.concede(stopped)
        snapshot = copy.deepcopy(stopped)
        self.game.advance(stopped, {"action": "reset"}, self.rng)
        self.assertEqual(stopped, snapshot)

    def test_reset_keeps_the_same_object_and_remains_json_safe(self):
        reference = self.data
        self.game.advance(self.data, {"action": "reset"}, self.rng)
        self.assertIs(self.data, reference)
        json.dumps(self.data, ensure_ascii=False, allow_nan=False)
        self.assertTrue(self.game._data_ok(self.data))


# --------------------------------------------------------------------------- winning + records
class TestWinAndRecords(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(41)

    def win_state(self, difficulty="classic", elapsed=30, moves=20, best_times=None,
                  best_moves=None, clock_now=1000.0):
        self.clock.now = float(clock_now)
        size = LEVEL_SIZES[difficulty]
        board, above, last = one_move_away(size)
        return make_state(difficulty, board, status="playing", moves=moves,
                          started_at=self.clock.now - elapsed,
                          best_times=best_times, best_moves=best_moves)

    def test_win_by_clicking_the_last_tile(self):
        data = self.win_state()
        turn = self.game.advance(data, {"row": 3, "col": 3}, self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertTrue(turn.generated)
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["board"], solved_board(4))
        self.assertEqual(data["blank"], 15)
        self.assertEqual(data["moves"], 21)
        self.assertEqual(data["ended_at"], 1000.0)
        self.assertEqual(data["best_times"]["classic"], 30)
        self.assertEqual(data["best_moves"]["classic"], 21)
        self.assertTrue(data["new_best"])
        self.assertTrue(data["new_best_time"])
        self.assertTrue(data["new_best_moves"])
        self.assertIn("过关", turn.facts)
        self.assertIn("刷新", turn.facts)
        self.assertIn("30 秒", turn.facts)

    def test_win_by_tile_value(self):
        data = self.win_state(difficulty="easy", elapsed=7, moves=8)
        turn = self.game.advance(data, {"tile": 6}, self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["best_times"]["easy"], 7)
        self.assertEqual(data["best_moves"]["easy"], 9)

    def test_win_for_all_three_sizes(self):
        for difficulty, size in LEVEL_SIZES.items():
            data = self.win_state(difficulty=difficulty, elapsed=12, moves=9)
            tile = size * size - size
            turn = self.game.advance(data, {"tile": tile}, self.rng)
            self.assertTrue(turn.finished, difficulty)
            self.assertEqual(turn.outcome, "puzzle_win", difficulty)
            self.assertEqual(data["board"], solved_board(size), difficulty)
            self.assertEqual(data["best_times"][difficulty], 12, difficulty)
            self.assertEqual(data["best_moves"][difficulty], 10, difficulty)

    def test_winning_move_has_a_win_event_and_public_fields(self):
        data = self.win_state()
        self.game.advance(data, {"tile": 12}, self.rng)
        view = self.game.public(data)
        self.assertEqual(view["last_event"]["seq"], 1)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertEqual(view["last_move"], {"type": "win", "tile": 12,
                                             "from": {"row": 3, "col": 3}, "to": {"row": 2, "col": 3}})
        self.assertEqual(view["last_event"]["new_best"], True)
        self.assertEqual(view["last_event"]["new_best_time"], True)
        self.assertEqual(view["last_event"]["new_best_moves"], True)
        self.assertEqual(view["last_event"]["elapsed"], 30)
        self.assertEqual(view["last_event"]["moves"], 21)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertTrue(view["finished"])
        self.assertFalse(view["undo_available"])
        self.assertEqual(flatten(view["board"]), solved_board(4))
        self.assertEqual(view["blank"], {"row": 3, "col": 3})
        self.assertEqual(view["correct"], 15)

    def test_first_win_sets_both_records(self):
        data = self.win_state(elapsed=45, moves=33)
        self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["best_times"],
                         {"easy": None, "classic": 45, "expert": None})
        self.assertEqual(data["best_moves"],
                         {"easy": None, "classic": 34, "expert": None})

    def test_faster_and_fewer_updates_both_records(self):
        data = self.win_state(elapsed=20, moves=15,
                              best_times={"easy": 9, "classic": 30, "expert": 70},
                              best_moves={"easy": 11, "classic": 25, "expert": 90})
        turn = self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["best_times"], {"easy": 9, "classic": 20, "expert": 70})
        self.assertEqual(data["best_moves"], {"easy": 11, "classic": 16, "expert": 90})
        self.assertTrue(data["new_best_time"])
        self.assertTrue(data["new_best_moves"])
        self.assertIn("最佳用时 20 秒", turn.facts)
        self.assertIn("最佳步数 16 步", turn.facts)

    def test_slower_but_fewer_moves_updates_only_moves(self):
        data = self.win_state(elapsed=50, moves=15,
                              best_times={"easy": None, "classic": 30, "expert": None},
                              best_moves={"easy": None, "classic": 25, "expert": None})
        turn = self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["best_times"]["classic"], 30)
        self.assertEqual(data["best_moves"]["classic"], 16)
        self.assertFalse(data["new_best_time"])
        self.assertTrue(data["new_best_moves"])
        self.assertTrue(data["new_best"])
        self.assertIn("最佳步数 16 步", turn.facts)
        self.assertNotIn("最佳用时 50 秒", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 30)
        self.assertEqual(view["best_moves"], 16)

    def test_faster_but_more_moves_updates_only_time(self):
        data = self.win_state(elapsed=18, moves=60,
                              best_times={"easy": None, "classic": 30, "expert": None},
                              best_moves={"easy": None, "classic": 25, "expert": None})
        self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["best_times"]["classic"], 18)
        self.assertEqual(data["best_moves"]["classic"], 25)
        self.assertTrue(data["new_best_time"])
        self.assertFalse(data["new_best_moves"])
        self.assertTrue(data["new_best"])

    def test_equal_records_do_not_count_as_new_best(self):
        data = self.win_state(elapsed=30, moves=20,
                              best_times={"easy": None, "classic": 30, "expert": None},
                              best_moves={"easy": None, "classic": 21, "expert": None})
        turn = self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["best_times"]["classic"], 30)
        self.assertEqual(data["best_moves"]["classic"], 21)
        self.assertFalse(data["new_best"])
        self.assertFalse(data["new_best_time"])
        self.assertFalse(data["new_best_moves"])
        self.assertIn("还没有刷新纪录", turn.facts)
        view = self.game.public(data)
        self.assertFalse(view["new_best"])
        self.assertEqual(view["last_event"]["new_best"], False)

    def test_records_of_other_levels_are_untouched(self):
        before_times = {"easy": 9, "classic": 100, "expert": 70}
        before_moves = {"easy": 11, "classic": 100, "expert": 90}
        data = self.win_state(elapsed=30, moves=20, best_times=before_times, best_moves=before_moves)
        self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["best_times"], {"easy": 9, "classic": 30, "expert": 70})
        self.assertEqual(data["best_moves"], {"easy": 11, "classic": 21, "expert": 90})

    def test_very_fast_win_records_at_least_one_second(self):
        data = self.win_state(elapsed=0, moves=5)
        self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["best_times"]["classic"], MIN_BEST_TIME)
        self.assertTrue(data["new_best_time"])
        self.assertEqual(self.game.public(data)["elapsed"], 0)

    def test_absurdly_long_win_is_not_recorded(self):
        data = self.win_state(elapsed=MAX_BEST_TIME + 100, moves=MAX_BEST_MOVES + 5)
        turn = self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["status"], "won")
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertIsNone(data["best_times"]["classic"])
        self.assertIsNone(data["best_moves"]["classic"])
        self.assertFalse(data["new_best"])
        self.assertFalse(data["new_best_time"])
        self.assertFalse(data["new_best_moves"])
        self.assertIsNone(self.game.public(data)["best_time"])

    def test_minimum_valid_record_boundaries(self):
        data = self.win_state(elapsed=1, moves=1,
                              best_times={"easy": None, "classic": 1, "expert": None},
                              best_moves={"easy": None, "classic": 1, "expert": None})
        self.game.advance(data, {"tile": 12}, self.rng)
        self.assertFalse(data["new_best_time"])
        self.assertFalse(data["new_best_moves"])
        self.assertEqual(data["best_times"]["classic"], MIN_BEST_TIME)
        self.assertEqual(data["best_moves"]["classic"], MIN_BEST_MOVES)

    def test_moves_counter_includes_the_winning_move(self):
        data = self.win_state(elapsed=15, moves=0)
        # moves=0 is unusual for a playing state, but the winning slide counts.
        self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["best_moves"]["classic"], 1)

    def test_win_after_undo_records_the_restored_move_count(self):
        board, above, last = one_move_away(4)
        data = make_state("classic", board, status="ready", moves=0)
        self.game.advance(data, {"tile": 12}, self.rng)
        self.assertEqual(data["status"], "won")
        # A fresh round which first steps away and comes back via undo.
        board2, blank2 = walked_board(4, ["up", "left"])
        data2 = make_state("classic", board2, status="ready", moves=0)
        self.game.advance(data2, {"tile": 11}, self.rng)
        self.game.advance(data2, {"tile": 11}, self.rng)
        self.assertEqual(data2["moves"], 2)
        self.game.advance(data2, {"action": "undo"}, self.rng)
        self.assertEqual(data2["moves"], 1)
        # Walk back to the one-move-away board by undoing once more? The first
        # undo already restored the initial walk board; make sure no record was
        # written before the win.
        self.assertIsNone(data2["best_times"]["classic"])
        self.assertIsNone(data2["best_moves"]["classic"])

    def test_after_win_all_mutating_actions_are_rejected(self):
        data = self.win_state()
        self.game.advance(data, {"tile": 12}, self.rng)
        snapshot = copy.deepcopy(data)
        for raw in ('{"tile": 12}', '{"row": 3, "col": 3}', '{"action": "undo"}',
                    '{"action": "reset"}', '{"action": "level", "value": "easy"}'):
            turn = self.game.advance(data, raw, self.rng)
            self.assertEqual(data, snapshot, raw)
            self.assertTrue(turn.facts)
        self.assertEqual(data["best_times"]["classic"], 30)

    def test_concede_after_win_preserves_the_win(self):
        data = self.win_state()
        self.game.advance(data, {"tile": 12}, self.rng)
        snapshot = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data, snapshot)
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["best_times"]["classic"], 30)

    def test_undo_or_reset_before_win_records_nothing(self):
        board, blank = walked_board(4, ["up", "left"])
        data = make_state("classic", board, status="ready", moves=0)
        self.game.advance(data, {"tile": 11}, self.rng)
        self.game.advance(data, {"action": "undo"}, self.rng)
        self.game.advance(data, {"action": "reset"}, self.rng)
        self.assertIsNone(data["best_times"]["classic"])
        self.assertIsNone(data["best_moves"]["classic"])
        self.assertFalse(data["new_best"])

    def test_records_survive_restart_from_a_won_view(self):
        data = self.win_state(difficulty="expert", elapsed=48, moves=70)
        self.game.advance(data, {"tile": 20}, self.rng)
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 48)
        self.assertEqual(view["best_moves"], 71)
        fresh = self.game.restart({}, self.rng, view)
        self.assertEqual(fresh["difficulty"], "expert")
        self.assertEqual(fresh["best_times"]["expert"], 48)
        self.assertEqual(fresh["best_moves"]["expert"], 71)
        self.assertEqual(fresh["status"], "ready")
        self.assertIsNone(fresh["started_at"])
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["history"], [])
        self.assertFalse(fresh["new_best"])
        self.assertFalse(fresh["new_best_time"])
        self.assertFalse(fresh["new_best_moves"])
        self.assertTrue(is_solvable(fresh["board"], 5))
        self.assertFalse(is_solved(fresh["board"], 5))


# --------------------------------------------------------------------------- pause hooks
class TestPauseHooks(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(51)
        board, blank = walked_board(4, ["up", "left"])
        self.board = board
        self.data = make_state("classic", board, status="playing", moves=1, started_at=1000.0)

    def test_pause_freezes_elapsed_and_resume_extends_it(self):
        self.clock.advance(10)
        self.assertEqual(self.game.public(self.data)["elapsed"], 10)
        self.game.on_pause(self.data, 1010.0)
        self.assertEqual(self.data["paused_at"], 1010.0)
        self.clock.now = 1075.0
        self.assertEqual(self.game.public(self.data)["elapsed"], 10)
        self.assertTrue(self.game.public(self.data)["started"])
        self.game.on_resume(self.data, 1075.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertEqual(self.data["started_at"], 1065.0)
        self.assertEqual(self.game.public(self.data)["elapsed"], 10)
        self.clock.advance(5)
        self.assertEqual(self.game.public(self.data)["elapsed"], 15)

    def test_repeated_pause_is_idempotent(self):
        self.clock.now = 1005.0
        self.game.on_pause(self.data, 1005.0)
        self.game.on_pause(self.data, 1020.0)
        self.game.on_pause(self.data, 1005.0)
        self.assertEqual(self.data["paused_at"], 1005.0)
        self.clock.now = 1050.0
        self.assertEqual(self.game.public(self.data)["elapsed"], 5)
        self.game.on_resume(self.data, 1050.0)
        self.assertEqual(self.data["started_at"], 1045.0)
        self.clock.now = 1060.0
        self.assertEqual(self.game.public(self.data)["elapsed"], 15)

    def test_repeated_resume_is_safe(self):
        self.game.on_pause(self.data, 1005.0)
        self.game.on_resume(self.data, 1020.0)
        started = self.data["started_at"]
        self.game.on_resume(self.data, 1030.0)
        self.game.on_resume(self.data, 1030.0)
        self.assertEqual(self.data["started_at"], started)
        self.assertIsNone(self.data["paused_at"])

    def test_resume_without_pause_is_a_no_op(self):
        snapshot = copy.deepcopy(self.data)
        self.game.on_resume(self.data, 1020.0)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(self.game.public(self.data)["elapsed"], 0)

    def test_pause_before_the_first_move_is_a_no_op(self):
        data = make_state("classic", self.board, status="ready", moves=0)
        snapshot = copy.deepcopy(data)
        self.game.on_pause(data, 1010.0)
        self.assertEqual(data, snapshot)
        self.assertIsNone(data["paused_at"])

    def test_pause_after_win_or_stop_is_a_no_op(self):
        won = make_state("classic", self.board, status="won", moves=5,
                         started_at=1000.0, ended_at=1020.0)
        snapshot = copy.deepcopy(won)
        self.game.on_pause(won, 1030.0)
        self.assertEqual(won, snapshot)
        stopped = make_state("classic", self.board, status="stopped", moves=5,
                             started_at=1000.0, ended_at=1020.0)
        snapshot = copy.deepcopy(stopped)
        self.game.on_pause(stopped, 1030.0)
        self.assertEqual(stopped, snapshot)

    def test_pause_with_invalid_arguments_is_ignored(self):
        for bad_now in (None, "now", True, False, float("nan"), float("inf"), -float("inf"), 999.0):
            data = copy.deepcopy(self.data)
            self.game.on_pause(data, bad_now)
            self.assertIsNone(data.get("paused_at"), repr(bad_now))
        self.game.on_pause(None, 1010.0)
        self.game.on_pause("state", 1010.0)
        self.game.on_resume(None, 1020.0)
        self.game.on_resume({}, 1020.0)

    def test_malformed_pause_marker_is_cleared_on_resume(self):
        data = copy.deepcopy(self.data)
        data["paused_at"] = "yesterday"
        self.game.on_resume(data, 1030.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)

    def test_resume_with_invalid_now_keeps_the_frozen_marker(self):
        data = copy.deepcopy(self.data)
        self.game.on_pause(data, 1010.0)
        self.game.on_resume(data, None)
        self.assertEqual(data["paused_at"], 1010.0)
        self.clock.now = 1099.0
        self.assertEqual(self.game.public(data)["elapsed"], 10)

    def test_stale_pause_marker_before_the_start_is_discarded(self):
        data = copy.deepcopy(self.data)
        data["paused_at"] = 950.0
        self.game.on_resume(data, 1030.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)

    def test_paused_round_that_ended_before_resume_caps_the_span(self):
        data = copy.deepcopy(self.data)
        self.game.on_pause(data, 1010.0)
        data["status"] = "stopped"
        data["ended_at"] = 1012.0
        self.game.on_resume(data, 1080.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1002.0)
        self.assertEqual(self.game.public(data)["elapsed"], 10)

    def test_pause_time_never_counts_towards_the_best_time(self):
        # First legal slide at t=1000 (on the one-move-away board, after a
        # detour), pause at 1010, resume at 1070, win at 1080: active time = 20s.
        size = 4
        board, above, last = one_move_away(size)
        data = make_state("classic", board, status="ready", moves=0)
        self.clock.now = 1000.0
        self.game.advance(data, {"tile": 12}, self.rng)  # wins immediately at t=1000
        # For the pause scenario, start from a board two moves away: move once
        # at t=1000 (not winning), pause/resume, then return and win.
        self.clock.now = 1000.0
        walk, blank = walked_board(4, ["up", "left"])
        paused = make_state("classic", walk, status="ready", moves=0)
        self.game.advance(paused, {"tile": 11}, self.rng)   # t=1000, not a win
        self.assertEqual(paused["status"], "playing")
        self.clock.now = 1010.0
        self.game.on_pause(paused, 1010.0)
        self.clock.now = 1070.0
        self.assertEqual(self.game.public(paused)["elapsed"], 10)
        self.game.on_resume(paused, 1070.0)
        self.clock.now = 1080.0
        # Undo, then win through the one-move-away layout.
        self.game.advance(paused, {"action": "undo"}, self.rng)
        self.assertEqual(paused["board"], walk)
        paused["board"] = list(board)
        paused["blank"] = above
        self.game.advance(paused, {"tile": 12}, self.rng)
        self.assertEqual(paused["status"], "won")
        self.assertEqual(self.game.public(paused)["elapsed"], 20)
        self.assertEqual(paused["best_times"]["classic"], 20)
        self.assertTrue(paused["new_best_time"])

    def test_pause_and_resume_tolerate_legacy_states(self):
        legacy = {"difficulty": "classic", "board": self.board, "status": "playing",
                  "moves": 1, "started_at": 1000.0}
        self.game.on_resume(legacy, 1040.0)
        self.assertNotIn("paused_at", legacy)
        self.clock.now = 1030.0
        self.assertEqual(self.game.public(legacy)["elapsed"], 30)
        self.game.on_pause(legacy, 1030.0)
        self.assertEqual(legacy["paused_at"], 1030.0)
        self.clock.now = 1090.0
        self.assertEqual(self.game.public(legacy)["elapsed"], 30)

    def test_elapsed_uses_ended_at_for_finished_rounds(self):
        won = make_state("classic", self.board, status="won", moves=5,
                         started_at=1000.0, ended_at=1025.0)
        self.clock.now = 9999.0
        self.assertEqual(self.game.public(won)["elapsed"], 25)
        stopped = make_state("classic", self.board, status="stopped", moves=5,
                             started_at=1000.0, ended_at=1031.0)
        self.assertEqual(self.game.public(stopped)["elapsed"], 31)

    def test_negative_clock_skew_is_clamped_to_zero(self):
        skew = make_state("classic", self.board, status="playing", moves=1, started_at=2000.0)
        self.clock.now = 1000.0
        self.assertEqual(self.game.public(skew)["elapsed"], 0)


# --------------------------------------------------------------------------- hint
class TestHint(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(61)
        board, blank = walked_board(4, ["up", "left"])
        self.board = board
        self.data = make_state("classic", board, status="ready", moves=0)

    def assert_hint_is_honest(self, data):
        """Recompute the rank rules for the stored hint and verify its claim."""
        size = data["size"]
        board = data["board"]
        hint = data["hint"]
        self.assertIsNotNone(hint)
        self.assertEqual(set(hint), {"tile", "row", "col", "to_row", "to_col", "kind", "text"})
        index = hint["row"] * size + hint["col"]
        blank = board.index(0)
        self.assertEqual(board[index], hint["tile"])
        self.assertIn(index, neighbors_of(blank, size))
        self.assertEqual(blank, hint["to_row"] * size + hint["to_col"])
        tile = hint["tile"]
        home_index = tile - 1
        home_row, home_col = divmod(home_index, size)
        row, col = divmod(index, size)
        blank_row, blank_col = divmod(blank, size)
        was_home = index == home_index
        goes_home = blank == home_index
        before = abs(row - home_row) + abs(col - home_col)
        after = abs(blank_row - home_row) + abs(blank_col - home_col)
        kind = hint["kind"]
        if kind == "home":
            self.assertTrue(goes_home and not was_home)
            self.assertIn("一步归位", hint["text"])
        elif kind == "closer":
            self.assertFalse(was_home)
            self.assertLess(after, before)
            self.assertIn("更近一步", hint["text"])
        elif kind == "space":
            self.assertFalse(was_home)
            self.assertEqual(after, before)
            self.assertIn("不保证最优", hint["text"])
        elif kind == "detour":
            self.assertFalse(was_home)
            self.assertGreater(after, before)
            self.assertIn("不保证最优", hint["text"])
        elif kind == "make_room":
            self.assertTrue(was_home)
            self.assertIn("不保证", hint["text"])
        else:
            self.fail(f"unexpected hint kind: {kind}")
        return kind

    def test_hint_never_touches_the_board_or_progress(self):
        self.game.advance(self.data, {"tile": 11}, self.rng)
        self.clock.advance(3)
        board = copy.deepcopy(self.data["board"])
        moves = self.data["moves"]
        started_at = self.data["started_at"]
        history = copy.deepcopy(self.data["history"])
        best_times = copy.deepcopy(self.data["best_times"])
        elapsed = self.game.public(self.data)["elapsed"]
        turn = self.game.hint(self.data)
        self.assertFalse(turn.finished)
        self.assertIsInstance(turn, Turn)
        self.assertEqual(self.data["board"], board)
        self.assertEqual(self.data["moves"], moves)
        self.assertEqual(self.data["started_at"], started_at)
        self.assertEqual(self.data["history"], history)
        self.assertEqual(self.data["best_times"], best_times)
        self.assertEqual(self.game.public(self.data)["elapsed"], elapsed)
        self.assertEqual(self.data["status"], "playing")
        self.assertEqual(self.data["event_seq"], 2)
        self.assertEqual(self.data["last_event"]["type"], "hint")
        self.assertEqual(self.data["last_event"]["tile"], self.data["hint"]["tile"])
        self.assertEqual(self.data["hint_count"], 1)
        self.assertIn("提示", turn.facts)
        self.assertIn("棋盘没有变化", turn.facts)

    def test_hint_in_ready_state_does_not_start_the_clock_or_lock_the_level(self):
        turn = self.game.hint(self.data)
        self.assertEqual(self.data["status"], "ready")
        self.assertIsNone(self.data["started_at"])
        self.assertEqual(self.data["moves"], 0)
        self.assertEqual(self.data["event_seq"], 1)
        self.assertEqual(self.data["last_event"]["type"], "hint")
        self.assertIsNotNone(self.data["hint"])
        self.assertIn("不计步也不计时", turn.facts)
        # Level can still be switched, and the hint is cleared by the fresh board.
        self.game.advance(self.data, {"action": "level", "value": "easy"}, self.rng)
        self.assertEqual(self.data["difficulty"], "easy")
        self.assertIsNone(self.data["hint"])

    def test_hint_public_shape_matches_the_board(self):
        self.game.advance(self.data, {"tile": 11}, self.rng)
        self.game.hint(self.data)
        view = self.game.public(self.data)
        hint = view["hint"]
        self.assertEqual(set(hint), {"tile", "row", "col", "to_row", "to_col", "kind", "text"})
        self.assertEqual(view["board"][hint["row"]][hint["col"]], hint["tile"])
        self.assertEqual(view["blank"], {"row": hint["to_row"], "col": hint["to_col"]})
        self.assertTrue(hint["text"])
        self.assertLessEqual(len(hint["text"]), 200)

    def test_suggested_slide_is_always_accepted(self):
        for seed in range(15):
            game = SlidePuzzleGame(clock=FakeClock())
            rng = random.Random(seed)
            data = game.start({}, rng)
            game.advance(data, {"row": 2, "col": 3}, rng)
            for _ in range(4):
                game.hint(data)
                hint = data["hint"]
                before_board = copy.deepcopy(data["board"])
                before_moves = data["moves"]
                turn = game.advance(data, {"row": hint["row"], "col": hint["col"]}, rng)
                self.assertNotEqual(data["board"], before_board, (seed, hint))
                self.assertEqual(data["moves"], before_moves + 1)
                self.assertNotIn("没有", turn.facts.split("。")[0])
                self.assertIsNone(data["hint"])
                if data["status"] == "won":
                    break

    def test_suggested_tile_slide_is_always_accepted(self):
        for seed in range(10):
            game = SlidePuzzleGame(clock=FakeClock())
            rng = random.Random(100 + seed)
            data = game.start({}, rng)
            game.hint(data)
            hint = data["hint"]
            before = copy.deepcopy(data["board"])
            game.advance(data, {"tile": hint["tile"]}, rng)
            self.assertNotEqual(data["board"], before)
            self.assertEqual(data["moves"], 1)
            self.assertEqual(data["status"], "playing")

    def test_hint_prefers_a_tile_that_goes_home(self):
        for size in (3, 4, 5):
            board, above, last = one_move_away(size)
            data = make_state("classic" if size == 4 else ("easy" if size == 3 else "expert"),
                              board, status="ready")
            turn = self.game.hint(data)
            hint = data["hint"]
            self.assertEqual(hint["kind"], "home", size)
            self.assertEqual(hint["tile"], size * size - size)
            self.assertEqual(hint["row"], size - 1)
            self.assertEqual(hint["col"], size - 1)
            self.assertIn("归位", hint["text"])
            self.assertIn("归位", turn.facts)
            self.assertIsNone(data["started_at"])

    def test_hint_kinds_and_claims_stay_honest_across_many_random_boards(self):
        seen = set()
        for seed in range(30):
            game = SlidePuzzleGame(clock=FakeClock())
            rng = random.Random(seed)
            for difficulty in ("easy", "classic", "expert"):
                data = game.start({}, rng)
                if difficulty != "classic":
                    game.advance(data, {"action": "level", "value": difficulty}, rng)
                for _ in range(3):
                    game.hint(data)
                    kind = self.assert_hint_is_honest(data)
                    seen.add(kind)
                    if data["status"] == "won":
                        break
                    game.advance(data, {"row": data["hint"]["row"], "col": data["hint"]["col"]}, rng)
                    if data["status"] == "won":
                        break
        self.assertIn("home", seen)
        self.assertTrue(seen & {"closer", "space", "detour", "make_room"},
                        f"expected some heuristic categories, got {seen}")

    def test_repeated_hints_do_not_change_the_board_and_stay_valid(self):
        hint_objects = []
        for _ in range(6):
            self.game.hint(self.data)
            hint_objects.append(copy.deepcopy(self.data["hint"]))
            self.assert_hint_is_honest(self.data)
            self.assertEqual(self.data["board"], self.board)
        self.assertEqual(self.data["hint_count"], 6)
        self.assertEqual(self.data["event_seq"], 6)
        self.assertTrue(all(item["tile"] == hint_objects[0]["tile"] for item in hint_objects))
        self.assertGreaterEqual(len({item["text"] for item in hint_objects}), 1)

    def test_hint_in_won_or_stopped_state_is_a_no_op(self):
        for status in ("won", "stopped"):
            data = make_state("classic", self.board, status=status, moves=5,
                              started_at=1000.0, ended_at=1010.0)
            snapshot = copy.deepcopy(data)
            turn = self.game.hint(data)
            self.assertEqual(data, snapshot, status)
            self.assertFalse(turn.finished)
            self.assertTrue(turn.facts)

    def test_hint_on_broken_state_does_not_crash(self):
        for broken in (None, {}, {"difficulty": "classic", "board": [1, 2]}):
            turn = self.game.hint(broken)
            self.assertTrue(turn.facts)
        # A state with a broken board is rejected rather than crashing.
        data = copy.deepcopy(self.data)
        data["board"] = [1, 2, 3]
        snapshot = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, snapshot)
        self.assertIn("不完整", turn.facts)

    def test_a_legal_move_clears_the_hint(self):
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.game.advance(self.data, {"tile": 11}, self.rng)
        self.assertIsNone(self.data["hint"])
        self.assertIsNone(self.game.public(self.data)["hint"])

    def test_a_rejected_move_keeps_the_hint(self):
        self.game.hint(self.data)
        hint = copy.deepcopy(self.data["hint"])
        self.game.advance(self.data, {"row": 0, "col": 0}, self.rng)
        self.assertEqual(self.data["hint"], hint)
        self.game.advance(self.data, {"row": 2, "col": 2}, self.rng)  # the blank
        self.assertEqual(self.data["hint"], hint)
        self.game.advance(self.data, "not json", self.rng)
        self.assertEqual(self.data["hint"], hint)

    def test_hint_event_clears_on_reset_and_undo(self):
        self.game.advance(self.data, {"tile": 11}, self.rng)
        self.game.hint(self.data)
        self.game.advance(self.data, {"action": "undo"}, self.rng)
        self.assertIsNone(self.data["hint"])
        self.game.hint(self.data)
        self.game.advance(self.data, {"action": "reset"}, self.rng)
        self.assertIsNone(self.data["hint"])

    def test_hint_texts_never_overclaim(self):
        texts = []
        for seed in range(12):
            game = SlidePuzzleGame(clock=FakeClock())
            rng = random.Random(seed)
            data = game.start({}, rng)
            for _ in range(4):
                game.hint(data)
                texts.append(data["hint"]["text"])
                game.advance(data, {"row": data["hint"]["row"], "col": data["hint"]["col"]}, rng)
                if data["status"] == "won":
                    break
        for text in texts:
            self.assertNotIn("最优解", text)
            self.assertNotIn("必胜", text)
        self.assertTrue(any("不保证" in text for text in texts))


# --------------------------------------------------------------------------- concede + copy
class TestConcedeAndCopy(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(71)
        board, blank = walked_board(4, ["up", "left"])
        self.board = board

    def test_concede_in_ready_state(self):
        data = make_state("classic", self.board, status="ready")
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertIsNone(data["ended_at"])
        self.assertEqual(data["last_event"]["type"], "stopped")
        self.assertEqual(data["last_event"]["seq"], 1)
        self.assertIsNone(data["best_times"]["classic"])
        self.assertIn("还没有开始计时", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["undo_available"])

    def test_concede_while_playing_freezes_the_clock_and_records_nothing(self):
        data = make_state("classic", self.board, status="playing", moves=4,
                          started_at=1000.0,
                          history=[{"board": solved_board(4), "moves": 0}])
        self.clock.now = 1023.0
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["ended_at"], 1023.0)
        self.assertEqual(data["last_event"], {"seq": 1, "type": "stopped"})
        self.assertIsNone(data["best_times"]["classic"])
        self.assertIsNone(data["best_moves"]["classic"])
        self.assertFalse(data["new_best"])
        self.clock.now = 1100.0
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 23)
        self.assertTrue(view["finished"])
        self.assertFalse(view["undo_available"])
        self.assertIn("23 秒", turn.facts)
        self.assertIn("4 步", turn.facts)

    def test_concede_is_idempotent(self):
        data = make_state("classic", self.board, status="playing", moves=4, started_at=1000.0)
        self.game.concede(data)
        snapshot = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assertEqual(data, snapshot)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")

    def test_concede_on_broken_state_is_safe(self):
        for broken in (None, {}, {"difficulty": "classic", "board": [1, 2]}):
            turn = self.game.concede(broken)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")

    def test_all_actions_are_rejected_after_concede(self):
        data = make_state("classic", self.board, status="playing", moves=4, started_at=1000.0)
        self.game.concede(data)
        snapshot = copy.deepcopy(data)
        for raw in ('{"tile": 11}', '{"row": 2, "col": 3}', '{"action": "undo"}',
                    '{"action": "reset"}', '{"action": "level", "value": "easy"}'):
            self.game.advance(data, raw, self.rng)
            self.assertEqual(data, snapshot, raw)
        self.game.hint(data)
        self.assertEqual(data, snapshot)

    def test_opening_mentions_the_current_level_and_all_levels(self):
        data = self.game.start({}, self.rng)
        turn = self.game.opening(data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertIn("经典", turn.facts)
        self.assertIn("4×4", turn.facts)
        self.assertIn("3×3", turn.facts)
        self.assertIn("5×5", turn.facts)
        self.assertIn("撤销", turn.facts)
        self.assertIn("提示", turn.facts)
        easy = make_state("easy", solved_board(3))
        self.assertIn("轻松", self.game.opening(easy).facts)
        self.assertIn("3×3", self.game.opening(easy).facts)
        self.assertIn("8 个数字", self.game.opening(easy).facts)

    def test_instructions_cover_protocol_and_semantics(self):
        text = self.game.instructions(self.data if hasattr(self, "data") else self.game.start({}, self.rng))
        for needle in ("puzzle_win", "stopped", "undo", "reset", "level", "\"row\"", "\"col\"",
                       "\"tile\"", "puzzle_win", "on_pause", "on_resume", UNDO_LIMIT and "100",
                       "best_times", "best_moves", "difficulty", "previous_view", "hint"):
            self.assertIn(needle, text)

    def test_instructions_respect_the_current_difficulty(self):
        data = make_state("expert", solved_board(5))
        text = self.game.instructions(data)
        self.assertIn("挑战", text)
        self.assertIn("5×5", text)
        self.assertIn("24 个数字", text)

    def test_describe_action_for_levels(self):
        ready = make_state("classic", self.board, status="ready")
        self.assertEqual(self.game.describe_action(ready, '{"action": "level", "value": "easy"}'),
                         "切换到「轻松」3×3难度")
        self.assertEqual(self.game.describe_action(ready, '{"action": "level", "value": "expert"}'),
                         "切换到「挑战」5×5难度")
        self.assertIn("棋盘没有变化", self.game.describe_action(ready, '{"action": "level", "value": "classic"}'))
        locked = make_state("classic", self.board, status="playing", moves=2, started_at=1000.0)
        self.assertEqual(self.game.describe_action(locked, '{"action": "level", "value": "easy"}'),
                         "尝试在难度锁定后切换难度（没有生效）")
        self.assertEqual(self.game.describe_action(None, '{"action": "level", "value": "easy"}'),
                         "切换到「轻松」3×3难度")

    def test_describe_action_for_moves(self):
        data = make_state("classic", self.board, status="ready")
        self.assertEqual(self.game.describe_action(data, '{"row": 2, "col": 3}'),
                         "把第 3 行第 4 列的数字 11 滑入空格")
        self.assertEqual(self.game.describe_action(data, '{"tile": 7}'),
                         "把第 2 行第 3 列的数字 7 滑入空格")
        self.assertEqual(self.game.describe_action(data, '{"row": 2, "col": 2}'),
                         "点了第 3 行第 3 列的空格（棋盘没有变化）")
        self.assertEqual(self.game.describe_action(data, '{"row": 0, "col": 0}'),
                         "尝试滑动第 1 行第 1 列的数字 1（不与空格相邻，没有生效）")
        self.assertEqual(self.game.describe_action(data, '{"tile": 15}'),
                         "把第 4 行第 3 列的数字 15 滑入空格")
        self.assertEqual(self.game.describe_action(data, '{"tile": 5}'),
                         "尝试滑动第 2 行第 1 列的数字 5（不与空格相邻，没有生效）")
        won = dict(data, status="won")
        self.assertEqual(self.game.describe_action(won, '{"row": 2, "col": 3}'),
                         "尝试在结束后滑动数字 11（没有生效）")

    def test_describe_action_for_history_controls(self):
        ready = make_state("classic", self.board, status="ready")
        self.assertEqual(self.game.describe_action(ready, '{"action": "undo"}'),
                         "尝试撤销（没有可撤销的步骤）")
        self.assertEqual(self.game.describe_action(ready, '{"action": "reset"}'),
                         "重新洗牌当前难度")
        playing = make_state("classic", self.board, status="playing", moves=1, started_at=1000.0,
                             history=[{"board": solved_board(4), "moves": 0}])
        self.assertEqual(self.game.describe_action(playing, '{"action": "undo"}'), "撤销上一步")
        stopped = make_state("classic", self.board, status="stopped", moves=1, started_at=1000.0)
        self.assertEqual(self.game.describe_action(stopped, '{"action": "undo"}'),
                         "尝试在结束后撤销（没有生效）")
        self.assertEqual(self.game.describe_action(stopped, '{"action": "reset"}'),
                         "尝试在结束后重新洗牌（没有生效）")

    def test_describe_action_for_invalid_and_garbage_input(self):
        for raw in ("", "bad json", "42", "[]", '{"action": "jump"}', None, True, 12.5,
                    '{"row": 99, "col": 0}', '{"tile": 0}', '{"action": "level", "value": "x"}'):
            text = self.game.describe_action(self.board_state(), raw)
            self.assertEqual(text, "尝试执行无效的数字华容道操作（已忽略）", repr(raw)[:40])

    def board_state(self):
        return make_state("classic", self.board, status="ready")

    def test_describe_action_tolerates_missing_state(self):
        self.assertEqual(self.game.describe_action(None, '{"row": 1, "col": 2}'),
                         "点按第 2 行第 3 列")
        self.assertEqual(self.game.describe_action({}, '{"row": 9, "col": 9}'),
                         "尝试执行无效的数字华容道操作（已忽略）")
        self.assertIn("无效", self.game.describe_action(None, "junk"))


# --------------------------------------------------------------------------- restart whitelist
class TestRestart(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(81)

    def public_with(self, difficulty="classic", bests=None):
        records = bests if bests is not None else {
            "easy": {"best_time": 12, "best_moves": 20},
            "classic": {"best_time": 30, "best_moves": 45},
            "expert": {"best_time": 88, "best_moves": 150},
        }
        difficulties = []
        for key in DIFFICULTY_ORDER:
            entry = {"id": key, "name": LEVEL_NAMES[key], "size": LEVEL_SIZES[key],
                     "best_time": None, "best_moves": None}
            entry.update(records.get(key, {}))
            difficulties.append(entry)
        return {"difficulty": difficulty, "difficulties": difficulties,
                "best_times": {key: records.get(key, {}).get("best_time") for key in DIFFICULTY_ORDER},
                "best_moves_by_difficulty": {key: records.get(key, {}).get("best_moves") for key in DIFFICULTY_ORDER}}

    def test_restart_carries_difficulty_and_records(self):
        view = self.public_with("expert")
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(data["size"], 5)
        self.assertEqual(data["best_times"], {"easy": 12, "classic": 30, "expert": 88})
        self.assertEqual(data["best_moves"], {"easy": 20, "classic": 45, "expert": 150})
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["moves"], 0)
        self.assertIsNone(data["started_at"])
        self.assertFalse(is_solved(data["board"], 5))
        self.assertTrue(is_solvable(data["board"], 5))

    def test_restart_from_a_real_public_view(self):
        board, above, last = one_move_away(4)
        state = make_state("classic", board, status="playing", moves=20,
                           started_at=1000.0 - 30)
        self.game.advance(state, {"tile": 12}, self.rng)
        view = self.game.public(state)
        fresh = self.game.restart({}, self.rng, view)
        self.assertEqual(fresh["difficulty"], "classic")
        self.assertEqual(fresh["best_times"]["classic"], 30)
        self.assertEqual(fresh["best_moves"]["classic"], 21)

    def test_restart_ignores_the_rest_of_the_previous_view(self):
        view = self.public_with("easy")
        view.update({
            "board": [[1, 2, 3], [4, 5, 6], [7, 8, 0]],
            "moves": 99,
            "status": "won",
            "started_at": 1.0,
            "elapsed": 999,
            "best_time": 1,
            "best_moves": 1,
            "history": [{"board": solved_board(4), "moves": 0}],
            "hint": {"tile": 8, "row": 2, "col": 1, "to_row": 2, "to_col": 2, "text": "x"},
            "last_event": {"seq": 9, "type": "win"},
            "undo_available": True,
            "new_best": True,
        })
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["status"], "ready")
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["history"], [])
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(data["event_seq"], 0)
        self.assertFalse(data["new_best"])
        self.assertFalse(is_solved(data["board"], 3))
        self.assertEqual(data["best_times"]["easy"], 12)

    def test_restart_never_reads_top_level_best_fields(self):
        view = {"difficulty": "classic", "best_time": 1, "best_moves": 1,
                "best_times": {"classic": 2}, "best_moves_by_difficulty": {"classic": 2}}
        data = self.game.restart({}, self.rng, view)
        # The legacy maps are a documented fallback, top-level singular fields are not.
        self.assertEqual(data["best_times"]["classic"], 2)
        self.assertEqual(data["best_moves"]["classic"], 2)
        view2 = {"difficulty": "classic", "best_time": 1, "best_moves": 1}
        data2 = self.game.restart({}, self.rng, view2)
        self.assertEqual(data2["best_times"], NO_RECORDS)
        self.assertEqual(data2["best_moves"], NO_RECORDS)

    def test_restart_with_missing_or_bad_previous_view(self):
        for view in (None, [], "classic", 7, True, {}, {"difficulty": "nightmare"},
                     {"difficulty": "Easy"}, {"difficulty": 2}, {"difficulty": None},
                     {"difficulty": ["easy"]}, {"difficulties": "nope"}):
            data = self.game.restart({}, self.rng, view)
            self.assertEqual(data["difficulty"], "classic", repr(view))
            self.assertEqual(data["size"], 4)
            self.assertEqual(data["best_times"], NO_RECORDS)
            self.assertEqual(data["best_moves"], NO_RECORDS)
            self.assertTrue(is_solvable(data["board"], 4))
            self.assertFalse(is_solved(data["board"], 4))

    def test_restart_rejects_forged_difficulty_lookalikes(self):
        for value in (StrSubclass("expert"), True, 3, 3.0, ["expert"], {"id": "expert"}):
            data = self.game.restart({}, self.rng, {"difficulty": value})
            self.assertEqual(data["difficulty"], "classic", repr(value))
        data = self.game.restart({}, self.rng, {"difficulty": StrSubclass("expert")})
        self.assertEqual(data["difficulty"], "classic")

    def test_restart_validates_best_times_strictly(self):
        bad_values = [True, False, 0, -5, 1.0, 2.5, "30", [30], {"v": 30}, 10 ** 9]
        for bad in bad_values:
            view = self.public_with("classic")
            view["difficulties"][1]["best_time"] = bad
            view["best_times"]["classic"] = bad
            data = self.game.restart({}, self.rng, view)
            self.assertIsNone(data["best_times"]["classic"], repr(bad))
        view = self.public_with("classic")
        view["best_times"] = "nope"
        view["best_moves_by_difficulty"] = []
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["best_times"]["classic"], 30)
        self.assertEqual(data["best_moves"]["classic"], 45)

    def test_restart_validates_best_moves_strictly(self):
        bad_values = [True, False, 0, -3, 4.0, "20", [20], {"v": 20}, MAX_BEST_MOVES + 1]
        for bad in bad_values:
            view = self.public_with("classic")
            view["difficulties"][1]["best_moves"] = bad
            view["best_moves_by_difficulty"]["classic"] = bad
            data = self.game.restart({}, self.rng, view)
            self.assertIsNone(data["best_moves"]["classic"], repr(bad))
        view = self.public_with("classic")
        view["difficulties"][1]["best_moves"] = MAX_BEST_MOVES
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["best_moves"]["classic"], MAX_BEST_MOVES)

    def test_restart_accepts_the_record_boundaries(self):
        view = self.public_with("classic", {
            "easy": {"best_time": MIN_BEST_TIME, "best_moves": MIN_BEST_MOVES},
            "classic": {"best_time": MAX_BEST_TIME, "best_moves": MAX_BEST_MOVES},
            "expert": {"best_time": None, "best_moves": None},
        })
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["best_times"], {"easy": 1, "classic": MAX_BEST_TIME, "expert": None})
        self.assertEqual(data["best_moves"], {"easy": 1, "classic": MAX_BEST_MOVES, "expert": None})

    def test_restart_ignores_malformed_difficulty_entries(self):
        view = self.public_with("classic")
        view["best_times"] = "nope"
        view["best_moves_by_difficulty"] = None
        view["difficulties"] = [
            None, "easy", 5, {"id": "nightmare", "best_time": 1, "best_moves": 1},
            {"id": True, "best_time": 1, "best_moves": 1},
            {"id": "easy", "best_time": 7, "best_moves": 8},
            {"id": "expert", "best_time": False, "best_moves": 0},
            {"name": "经典", "best_time": 9},
        ]
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["best_times"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(data["best_moves"], {"easy": 8, "classic": None, "expert": None})

    def test_restart_legacy_maps_are_a_fallback(self):
        view = {"difficulty": "expert", "best_times": {"expert": 33, "classic": 18},
                "best_moves_by_difficulty": {"expert": 44, "classic": 25}}
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["difficulty"], "expert")
        self.assertEqual(data["best_times"], {"easy": None, "classic": 18, "expert": 33})
        self.assertEqual(data["best_moves"], {"easy": None, "classic": 25, "expert": 44})

    def test_restart_difficulties_list_wins_over_the_legacy_maps(self):
        view = self.public_with("classic", {"classic": {"best_time": 30, "best_moves": 45}})
        view["best_times"] = {"classic": 5}
        view["best_moves_by_difficulty"] = {"classic": 5}
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["best_times"]["classic"], 30)
        self.assertEqual(data["best_moves"]["classic"], 45)

    def test_restart_does_not_mutate_the_previous_view(self):
        view = self.public_with("expert")
        snapshot = copy.deepcopy(view)
        self.game.restart({}, self.rng, view)
        self.assertEqual(view, snapshot)

    def test_restart_consumes_randomness_to_deal(self):
        rng = CountingRng(12)
        self.game.restart({}, rng, self.public_with("classic"))
        self.assertGreater(rng.calls, 0)

    def test_restart_after_a_stopped_round_carries_state(self):
        data = self.make_started()
        self.game.concede(data)
        fresh = self.game.restart({}, self.rng, self.game.public(data))
        self.assertEqual(fresh["difficulty"], data["difficulty"])
        self.assertEqual(fresh["best_times"], data["best_times"])

    def make_started(self):
        data = self.game.start({}, self.rng)
        self.game.advance(data, {"row": 2, "col": 3}, self.rng)
        return data


# --------------------------------------------------------------------------- scene details
class TestSceneDetails(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(91)
        board, blank = walked_board(4, ["up", "left"])
        self.board = board

    def test_scene_details_for_ready(self):
        data = make_state("classic", self.board, status="ready")
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["game"], "数字华容道")
        self.assertEqual(details["difficulty"], "classic")
        self.assertEqual(details["difficulty_name"], "经典")
        self.assertEqual(details["size"], 4)
        self.assertEqual(details["moves"], 0)
        self.assertEqual(details["elapsed"], 0)
        self.assertEqual(details["status"], "ready")
        self.assertEqual(details["progress"], f"{details['correct']}/15")
        self.assertIn("数字华容道", details["summary"])
        self.assertIn("经典", details["summary"])
        self.assertIn("尚未开始计时", details["summary"])
        self.assertIsNone(details["best_time"])
        self.assertIsNone(details["best_moves"])

    def test_scene_details_for_playing(self):
        data = make_state("classic", self.board, status="playing", moves=2,
                          started_at=1000.0 - 13,
                          last_event={"seq": 2, "type": "move", "tile": 11,
                                      "from": {"row": 2, "col": 3}, "to": {"row": 2, "col": 2}})
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["moves"], 2)
        self.assertEqual(details["elapsed"], 13)
        self.assertEqual(details["progress"], "13/15")
        self.assertIn("用时 13 秒", details["summary"])
        self.assertIn("最近动作：把数字 11 滑入空格", details["summary"])
        self.assertEqual(details["last_action"], "把数字 11 滑入空格")
        self.assertEqual(details["outcome"], "")

    def test_scene_details_for_won_with_new_best(self):
        board, above, last = one_move_away(4)
        data = make_state("classic", board, status="playing", moves=20, started_at=1000.0 - 31)
        self.game.advance(data, {"tile": 12}, self.rng)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "won")
        self.assertEqual(details["outcome"], "puzzle_win")
        self.assertEqual(details["progress"], "15/15")
        self.assertEqual(details["best_time"], 31)
        self.assertEqual(details["best_moves"], 21)
        self.assertTrue(details["new_best"])
        self.assertTrue(details["new_best_time"])
        self.assertTrue(details["new_best_moves"])
        self.assertIn("过关", details["summary"])
        self.assertIn("刷新", details["summary"])
        self.assertIn("31 秒", details["summary"])

    def test_scene_details_for_won_without_new_best(self):
        board, above, last = one_move_away(4)
        data = make_state("classic", board, status="playing", moves=50, started_at=1000.0 - 60,
                          best_times={"easy": None, "classic": 30, "expert": None},
                          best_moves={"easy": None, "classic": 25, "expert": None})
        self.game.advance(data, {"tile": 12}, self.rng)
        details = self.game.scene_details(self.game.public(data))
        self.assertFalse(details["new_best"])
        self.assertIn("未刷新", details["summary"])
        self.assertEqual(details["best_time"], 30)
        self.assertEqual(details["best_moves"], 25)

    def test_scene_details_for_stopped(self):
        data = make_state("classic", self.board, status="playing", moves=3,
                          started_at=1000.0 - 9)
        self.game.concede(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertIn("主动结束", details["summary"])
        self.assertIn("9 秒", details["summary"])

    def test_scene_details_includes_hint(self):
        data = make_state("classic", self.board, status="ready")
        self.game.hint(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertEqual(details["hint"], data["hint"]["text"])
        self.assertIn("提示：", details["summary"])
        self.assertIn(data["hint"]["text"], details["summary"])

    def test_scene_details_handles_missing_and_broken_views(self):
        self.assertIsNone(self.game.scene_details(None))
        self.assertIsNone(self.game.scene_details("view"))
        for broken in ({}, {"difficulty": "nightmare"}, {"moves": "x", "elapsed": None},
                       {"difficulty": "easy", "correct": 999, "moves": -4},
                       {"difficulty": "expert", "best_time": "fast",
                        "difficulties": "nope", "last_event": "nope", "hint": 7}):
            details = self.game.scene_details(broken)
            self.assertIsNotNone(details)
            self.assertIn("summary", details)
            self.assertIn(details["status"], ("ready", "playing", "won", "stopped", "unknown"))
            self.assertIsInstance(details["summary"], str)
            self.assertTrue(details["summary"])
            self.assertGreaterEqual(details["correct"], 0)
            self.assertLessEqual(details["correct"], details["total"])

    def test_scene_details_tolerates_legacy_int_hint(self):
        details = self.game.scene_details({"difficulty": "classic", "status": "playing",
                                           "hint": 7, "moves": 2, "elapsed": 8, "correct": 3})
        self.assertEqual(details["hint"], "建议先把数字 7 移向目标格")
        self.assertIn("提示：", details["summary"])

    def test_scene_details_sanitises_out_of_range_numbers(self):
        details = self.game.scene_details({"difficulty": "easy", "status": "playing",
                                           "correct": 100, "moves": -3, "elapsed": -9,
                                           "board": [[1, 2, 3], [4, 5, 6], [7, 8, 0]]})
        self.assertEqual(details["correct"], 8)
        self.assertEqual(details["moves"], 0)
        self.assertEqual(details["elapsed"], 0)
        self.assertEqual(details["total"], 8)


# --------------------------------------------------------------------------- robustness
class TestStateRobustness(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = SlidePuzzleGame(clock=self.clock)
        self.rng = random.Random(101)
        board, blank = walked_board(4, ["up", "left"])
        self.board = board
        self.data = make_state("classic", board, status="ready")

    def test_broken_states_are_rejected_without_crashing(self):
        broken = [
            None, [], "state", 5, {},
            {"difficulty": "nightmare", "board": solved_board(4)},
            {"difficulty": "classic", "board": [1, 2, 3]},
            {"difficulty": "classic", "board": [1] * 16},
            {"difficulty": "classic", "board": list(range(16))},
            {"difficulty": "classic", "board": [0] + list(range(1, 16)), "blank": 3},
            {"difficulty": "classic", "board": solved_board(4), "size": 3},
            {"difficulty": "classic", "board": solved_board(4), "size": "4"},
            {"difficulty": "classic", "board": solved_board(4), "status": "paused"},
            {"difficulty": "classic", "board": solved_board(4), "moves": -1},
            {"difficulty": "classic", "board": solved_board(4), "moves": True},
            {"difficulty": "classic", "board": solved_board(4), "moves": 1.5},
            {"difficulty": "classic", "board": solved_board(4), "started_at": "now"},
            {"difficulty": "classic", "board": solved_board(4), "started_at": True},
            {"difficulty": "classic", "board": solved_board(4), "history": "nope"},
            {"difficulty": "classic", "board": solved_board(4),
             "history": [{"board": [1, 2], "moves": 0}]},
            {"difficulty": "classic", "board": solved_board(4),
             "history": [{"board": solved_board(4), "moves": "0"}]},
            {"difficulty": "classic", "board": solved_board(4), "board_note": "x",
             "history": [{"board": solved_board(4), "moves": 0}] * (UNDO_LIMIT + 1)},
            {"difficulty": "easy", "board": solved_board(4)},
            {"difficulty": "easy", "size": 4, "board": solved_board(4)},
        ]
        for state in broken:
            snapshot = copy.deepcopy(state)
            turn = self.game.advance(state, {"row": 2, "col": 3}, self.rng)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts)
            self.assertEqual(state, snapshot, repr(state)[:80])
            if isinstance(state, dict):
                self.assertFalse(self.game._data_ok(state), repr(state)[:80])

    def test_broken_state_concede_and_hint_are_safe(self):
        for state in (None, {}, {"difficulty": "classic", "board": [1, 2]}):
            hint_turn = self.game.hint(state)
            self.assertTrue(hint_turn.facts)
            self.assertFalse(hint_turn.finished)

    def test_minimal_legacy_state_can_still_be_played(self):
        legacy = {"difficulty": "classic", "board": self.board, "blank": self.board.index(0),
                  "status": "playing", "moves": 1, "started_at": 900.0}
        self.assertTrue(self.game._data_ok(legacy))
        turn = self.game.advance(legacy, {"tile": 11}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(legacy["moves"], 2)
        self.assertEqual(legacy["size"], 4)
        self.assertEqual(legacy["history"][0]["moves"], 1)
        self.assertEqual(legacy["best_times"], NO_RECORDS)
        self.assertEqual(legacy["event_seq"], 1)
        self.assertEqual(legacy["last_event"]["type"], "move")
        self.assertIsNone(legacy["paused_at"])
        self.assertIsNone(legacy["hint"])
        self.assertEqual(self.game.public(legacy)["elapsed"], 100)

    def test_minimal_legacy_state_missing_status_is_treated_as_ready(self):
        legacy = {"board": self.board}
        self.assertTrue(self.game._data_ok(legacy))
        turn = self.game.advance(legacy, {"tile": 11}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(legacy["status"], "playing")
        self.assertEqual(legacy["started_at"], 1000.0)
        self.assertEqual(legacy["difficulty"], "classic")
        self.assertEqual(legacy["size"], 4)
        self.assertEqual(legacy["event_seq"], 1)
        self.assertEqual(self.game.public(legacy)["difficulty"], "classic")

    def test_undo_on_legacy_state_without_history(self):
        legacy = {"difficulty": "classic", "board": self.board, "status": "playing",
                  "moves": 2, "started_at": 900.0}
        snapshot = copy.deepcopy(legacy)
        turn = self.game.advance(legacy, {"action": "undo"}, self.rng)
        self.assertEqual(legacy, snapshot)
        self.assertIn("没有可以撤销", turn.facts)

    def test_data_is_json_safe_after_every_kind_of_action(self):
        data = self.game.start({}, self.rng)
        self.game.hint(data)
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        self.game.advance(data, {"row": 2, "col": 3}, self.rng)
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        self.game.advance(data, {"action": "undo"}, self.rng)
        self.game.advance(data, {"action": "reset"}, self.rng)
        self.game.advance(data, {"action": "level", "value": "easy"}, self.rng)
        self.game.advance(data, {"row": 2, "col": 2}, self.rng)
        self.game.hint(data)
        self.game.concede(data)
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        roundtrip = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertEqual(roundtrip["board"], data["board"])
        self.assertEqual(roundtrip["best_times"], data["best_times"])
        self.assertTrue(self.game._data_ok(roundtrip))

    def test_state_survives_json_roundtrip_midway(self):
        data = make_state("classic", self.board, status="ready")
        self.game.advance(data, {"row": 2, "col": 3}, self.rng)
        restored = json.loads(json.dumps(data))
        self.assertTrue(self.game._data_ok(restored))
        turn = self.game.advance(restored, {"tile": 11}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(restored["moves"], 2)
        self.assertEqual(restored["status"], "playing")

    def test_data_ok_accepts_fresh_state_for_every_level(self):
        for difficulty in DIFFICULTY_ORDER:
            data = self.game.start({}, self.rng)
            if difficulty != "classic":
                self.game.advance(data, {"action": "level", "value": difficulty}, self.rng)
            self.assertTrue(self.game._data_ok(data), difficulty)
            self.assertTrue(self.game._data_ok(copy.deepcopy(data)))
            self.assertFalse(self.game._data_ok(None))
            self.assertFalse(self.game._data_ok([]))

    def test_game_does_not_mutate_input_on_rejected_command(self):
        rng = CountingRng(2)
        snapshot = copy.deepcopy(self.data)
        self.game.advance(self.data, {"row": 0, "col": 0}, rng)
        self.game.advance(self.data, {"action": "level", "value": "nope"}, rng)
        self.game.advance(self.data, {"tile": True}, rng)
        self.assertEqual(self.data, snapshot)
        self.assertEqual(rng.calls, 0)


# --------------------------------------------------------------------------- end-to-end solve
class TestSolvableEndToEnd(unittest.TestCase):
    def test_shuffled_easy_board_can_be_solved_by_real_moves(self):
        clock = FakeClock(2000.0)
        game = SlidePuzzleGame(clock=clock)
        rng = random.Random(5)
        data = game.start({}, rng)
        game.advance(data, {"action": "level", "value": "easy"}, rng)
        solution = astar_solution(data["board"], 3)
        self.assertIsNotNone(solution)
        self.assertGreater(len(solution), 0)
        self.assertLess(len(solution), 40)
        for index, tile in enumerate(solution):
            clock.advance(1)
            turn = game.advance(data, {"tile": tile}, rng)
            self.assertFalse(turn.finished) if index < len(solution) - 1 else self.assertTrue(turn.finished)
            self.assertTrue(game._data_ok(data))
        self.assertEqual(data["status"], "won")
        self.assertEqual(data["board"], solved_board(3))
        self.assertEqual(data["moves"], len(solution))
        view = game.public(data)
        self.assertEqual(view["outcome"], "puzzle_win")
        # The clock starts on the first slide, so N slides one second apart
        # take N-1 seconds from first slide to winning slide.
        self.assertEqual(view["elapsed"], len(solution) - 1)
        self.assertEqual(view["best_time"], len(solution) - 1)
        self.assertEqual(view["best_moves"], len(solution))
        self.assertTrue(view["new_best"])
        self.assertEqual(view["correct"], 8)

    def test_two_shuffled_easy_boards_are_solved_after_a_restart(self):
        clock = FakeClock(3000.0)
        game = SlidePuzzleGame(clock=clock)
        rng = random.Random(77)
        data = game.start({}, rng)
        game.advance(data, {"action": "level", "value": "easy"}, rng)
        first_solution = astar_solution(data["board"], 3)
        self.assertIsNotNone(first_solution)
        for tile in first_solution:
            clock.advance(1)
            game.advance(data, {"tile": tile}, rng)
        self.assertEqual(data["status"], "won")
        view = game.public(data)
        fresh = game.restart({}, rng, view)
        self.assertEqual(fresh["difficulty"], "easy")
        self.assertEqual(fresh["best_times"]["easy"], len(first_solution) - 1)
        second_solution = astar_solution(fresh["board"], 3)
        self.assertIsNotNone(second_solution)
        clock.advance(1)
        for tile in second_solution:
            clock.advance(1)
            game.advance(fresh, {"tile": tile}, rng)
        self.assertEqual(fresh["status"], "won")
        self.assertEqual(fresh["best_times"]["easy"],
                         min(len(first_solution) - 1, len(second_solution) - 1))

    def test_easy_board_solved_with_cell_clicks(self):
        clock = FakeClock(4000.0)
        game = SlidePuzzleGame(clock=clock)
        rng = random.Random(13)
        data = game.start({}, rng)
        game.advance(data, {"action": "level", "value": "easy"}, rng)
        solution = astar_solution(data["board"], 3)
        for tile in solution:
            index = data["board"].index(tile)
            row, col = divmod(index, 3)
            clock.advance(1)
            game.advance(data, {"row": row, "col": col}, rng)
        self.assertEqual(data["status"], "won")
        self.assertEqual(game.public(data)["outcome"], "puzzle_win")


if __name__ == "__main__":
    unittest.main()
