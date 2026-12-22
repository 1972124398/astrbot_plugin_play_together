"""Rules, scoring, undo, endings and public projection for 2048."""

import copy
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game
from astrbot_plugin_play_together.merge_game import (
    DIRECTION_LABELS,
    DIRECTIONS,
    Merge2048Game,
)

SIZE = 4
TARGET = 2048
EMPTY = [[0, 0, 0, 0] for _ in range(SIZE)]
PUBLIC_KEYS = {"board", "score", "moves", "target", "max_tile", "best_score",
               "legal_actions", "undo_available", "last_move", "status"}


def empty_board():
    return [[0, 0, 0, 0] for _ in range(SIZE)]


def slide_row_left(row):
    values = [value for value in row if value]
    result = []
    index = 0
    while index < len(values):
        if index + 1 < len(values) and values[index] == values[index + 1]:
            result.append(values[index] * 2)
            index += 2
        else:
            result.append(values[index])
            index += 1
    return result + [0] * (SIZE - len(result))


def rotate_clockwise(board):
    return [list(row) for row in zip(*board[::-1])]


def reference_slide(board, direction):
    """Independent oracle: rotate the board, slide rows left, rotate back."""
    rotated = [row[:] for row in board]
    turns = {"left": 0, "up": 3, "down": 1, "right": 2}[direction]
    for _ in range(turns):
        rotated = rotate_clockwise(rotated)
    rotated = [slide_row_left(row) for row in rotated]
    for _ in range((SIZE - turns) % SIZE):
        rotated = rotate_clockwise(rotated)
    return rotated


def random_board(rng, fill=0.62, values=(2, 4, 8, 16, 32, 64, 128)):
    board = empty_board()
    for row in range(SIZE):
        for col in range(SIZE):
            if rng.random() < fill:
                board[row][col] = rng.choice(values)
    return board


class StubRng:
    """Deterministic RNG exposing the two calls spawning is allowed to use."""

    def __init__(self, rolls=None, picks=None, default_roll=0.5, default_pick=0):
        self.rolls = list(rolls or [])
        self.picks = list(picks or [])
        self.default_roll = default_roll
        self.default_pick = default_pick
        self.roll_calls = 0
        self.pick_calls = 0

    def random(self):
        self.roll_calls += 1
        return self.rolls.pop(0) if self.rolls else self.default_roll

    def randrange(self, stop):
        self.pick_calls += 1
        value = self.picks.pop(0) if self.picks else self.default_pick
        return value % stop

    @property
    def calls(self):
        return self.roll_calls + self.pick_calls


class Merge2048Tests(unittest.TestCase):
    def setUp(self):
        self.game = Merge2048Game()

    # ------------------------------------------------------------------ helpers
    def state(self, board, **overrides):
        data = {"board": [row[:] for row in board], "score": 0, "moves": 0, "target": TARGET,
                "best_score": 0, "over": "", "history": [], "last_move": None, "undo_limit": 5}
        data.update(overrides)
        return data

    def snapshot(self, data):
        return {"board": copy.deepcopy(data["board"]), "score": data["score"], "moves": data["moves"]}

    def without_spawn(self, data):
        """Return the board with the freshly spawned tile removed."""
        board = copy.deepcopy(data["board"])
        spawned = data["last_move"]["spawned"]
        self.assertIsInstance(spawned, dict)
        row, col, value = spawned["row"], spawned["col"], spawned["value"]
        self.assertIn(value, (2, 4))
        self.assertEqual(board[row][col], value)
        board[row][col] = 0
        return board

    def play(self, board, direction, rng=None, **overrides):
        data = self.state(board, **overrides)
        turn = self.game.advance(data, {"direction": direction}, rng or StubRng())
        return data, turn

    # ------------------------------------------------------------------ contract
    def test_metadata_controls_and_copy_follow_the_game_contract(self):
        game = self.game
        self.assertIsInstance(game, Game)
        self.assertEqual(game.name, "2048 方阵")
        self.assertIs(game.category, PUZZLE_GAMES)
        self.assertEqual(game.category.key, "puzzle")
        for alias in ("2048", "数字合并", "合并方阵"):
            self.assertIn(alias, game.aliases)
        self.assertEqual(game.web_script, "games/merge2048.js")
        self.assertEqual(len(game.icon), 1)
        controls = game.controls({})
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")
        instructions = game.instructions({})
        for phrase in ("4×4", "2048", "合并", "90%", "10%", "撤销"):
            self.assertIn(phrase, instructions)
        self.assertGreaterEqual(len(game.quick_messages), 3)
        for item in game.quick_messages:
            self.assertEqual(len(item), 2)
            self.assertTrue(all(isinstance(part, str) and part.strip() for part in item))
        opening = game.opening({})
        self.assertTrue(opening.facts)
        self.assertIn("2048", opening.facts)
        self.assertFalse(opening.finished)
        self.assertIn("向左", game.describe_action({}, "left"))

    # ------------------------------------------------------------------ start
    def test_initial_state_has_exactly_two_tiles_and_zero_score(self):
        rng = random.Random(1)
        data = self.game.start({}, rng)
        self.assertEqual(len(data["board"]), SIZE)
        self.assertTrue(all(len(row) == SIZE for row in data["board"]))
        tiles = [(row, col, value) for row in range(SIZE) for col in range(SIZE)
                 if (value := data["board"][row][col])]
        self.assertEqual(len(tiles), 2)
        self.assertTrue(all(value in (2, 4) for _, _, value in tiles))
        view = self.game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["score"], 0)
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["target"], 2048)
        self.assertEqual(view["max_tile"], max(value for _, _, value in tiles))
        self.assertEqual(view["best_score"], 0)
        self.assertIsNone(view["last_move"])
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["status"], "playing")
        self.assertTrue(view["legal_actions"])
        self.assertTrue(set(view["legal_actions"]) <= set(DIRECTIONS))
        # A fixed seed is reproducible; the stored state stays JSON serializable.
        again = self.game.start({}, random.Random(1))
        self.assertEqual(again["board"], data["board"])
        json.dumps(data)

    def test_initial_spawn_uses_rng_for_value_and_distinct_empty_cells(self):
        rng = StubRng(rolls=[0.05, 0.95], picks=[0, 4])
        data = self.game.start({}, rng)
        self.assertEqual(data["board"][0][0], 4)
        self.assertEqual(data["board"][1][1], 2)
        self.assertEqual(sum(bool(value) for row in data["board"] for value in row), 2)
        self.assertEqual(rng.roll_calls, 2)
        self.assertEqual(rng.pick_calls, 2)
        rng = StubRng(rolls=[0.1, 0.95], picks=[0, 4])
        data = self.game.start({}, rng)
        self.assertEqual(data["board"][0][0], 2)

    # ------------------------------------------------------------------ merges
    def test_each_tile_merges_at_most_once_per_move(self):
        zero = [0, 0, 0, 0]
        cases = [
            ("left", [[2, 2, 2, 2], zero[:], zero[:], zero[:]],
             [[4, 4, 0, 0], zero[:], zero[:], zero[:]], 8),
            ("left", [[2, 2, 4, 0], zero[:], zero[:], zero[:]],
             [[4, 4, 0, 0], zero[:], zero[:], zero[:]], 4),
            ("left", [[2, 2, 2, 0], zero[:], zero[:], zero[:]],
             [[4, 2, 0, 0], zero[:], zero[:], zero[:]], 4),
            ("left", [[4, 4, 8, 8], zero[:], zero[:], zero[:]],
             [[8, 16, 0, 0], zero[:], zero[:], zero[:]], 24),
            ("left", [[2, 0, 2, 0], zero[:], zero[:], zero[:]],
             [[4, 0, 0, 0], zero[:], zero[:], zero[:]], 4),
            ("left", [[2, 2, 0, 0], [2, 2, 0, 0], zero[:], zero[:]],
             [[4, 0, 0, 0], [4, 0, 0, 0], zero[:], zero[:]], 8),
            ("right", [zero[:], zero[:], [2, 2, 2, 2], zero[:]],
             [zero[:], zero[:], [0, 0, 4, 4], zero[:]], 8),
            ("right", [[4, 4, 2, 2], zero[:], zero[:], zero[:]],
             [[0, 0, 8, 4], zero[:], zero[:], zero[:]], 12),
            ("up", [[0, 2, 0, 0], [0, 2, 0, 0], [0, 2, 0, 0], [0, 2, 0, 0]],
             [[0, 4, 0, 0], [0, 4, 0, 0], zero[:], zero[:]], 8),
            ("down", [[0, 0, 2, 0], [0, 0, 2, 0], [0, 0, 4, 0], [0, 0, 8, 0]],
             [zero[:], [0, 0, 4, 0], [0, 0, 4, 0], [0, 0, 8, 0]], 4),
        ]
        for direction, board, expected, gained in cases:
            with self.subTest(direction=direction, board=board):
                original = copy.deepcopy(board)
                data, turn = self.play(board, direction)
                self.assertEqual(board, original, "the supplied board must not be mutated")
                self.assertFalse(turn.finished)
                self.assertEqual(self.without_spawn(data), expected)
                self.assertEqual(data["last_move"]["direction"], direction)
                self.assertEqual(data["last_move"]["gained"], gained)
                self.assertEqual(data["score"], gained)
                self.assertEqual(data["moves"], 1)
                self.assertEqual(data["best_score"], gained)
        # Merge bookkeeping used by the animation layer.
        data, _ = self.play([[2, 2, 2, 2], zero[:], zero[:], zero[:]], "left")
        self.assertEqual(data["last_move"]["merges"],
                         [{"row": 0, "col": 0, "value": 4}, {"row": 0, "col": 1, "value": 4}])

    def test_slide_matches_an_independent_reference_oracle(self):
        for seed in range(24):
            board = random_board(random.Random(seed), fill=0.6)
            for direction in DIRECTIONS:
                with self.subTest(seed=seed, direction=direction):
                    expected = reference_slide(board, direction)
                    data, turn = self.play(board, direction)
                    if expected == board:
                        self.assertEqual(data["moves"], 0)
                        self.assertEqual(data["board"], board)
                        self.assertIsNone(data["last_move"])
                        self.assertIn("滑不动", turn.facts)
                    else:
                        self.assertEqual(data["moves"], 1)
                        self.assertEqual(self.without_spawn(data), expected)
                        self.assertEqual(data["last_move"]["direction"], direction)

    # ------------------------------------------------------------------ scoring
    def test_score_adds_every_merge_and_best_score_is_a_high_water_mark(self):
        zero = [0, 0, 0, 0]
        data, turn = self.play([[8, 8, 0, 0], [4, 4, 4, 4], zero[:], zero[:]], "left",
                               score=5, moves=3, best_score=7)
        self.assertFalse(turn.finished)
        self.assertEqual(data["score"], 5 + 16 + 16)
        self.assertEqual(data["best_score"], 37)
        self.assertEqual(data["moves"], 4)
        self.assertEqual(data["last_move"]["gained"], 32)
        view = self.game.public(data)
        self.assertEqual((view["score"], view["best_score"], view["moves"], view["max_tile"]),
                         (37, 37, 4, 16))
        # A later gain raises both, then undo restores the score but keeps the record.
        data["board"] = [[16, 0, 0, 0], [8, 8, 0, 0], zero[:], zero[:]]
        turn = self.game.advance(data, "left", StubRng(rolls=[0.5], picks=[0]))
        self.assertFalse(turn.finished)
        self.assertEqual(data["last_move"]["gained"], 16)
        self.assertEqual((data["score"], data["best_score"], data["moves"]), (53, 53, 5))
        turn = self.game.advance(data, "undo", StubRng())
        self.assertFalse(turn.finished)
        view = self.game.public(data)
        self.assertEqual((view["score"], view["best_score"], view["moves"]), (37, 53, 4))
        self.assertEqual(view["max_tile"], 16)

    # ------------------------------------------------------------------ legality
    def test_legal_actions_follow_the_board_and_wrong_directions_change_nothing(self):
        data = self.state([[2, 0, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]],
                          score=12, moves=3, best_score=20,
                          history=[{"board": [[4, 0, 0, 0]] + EMPTY[1:], "score": 8, "moves": 2}],
                          last_move={"action": "move", "direction": "right", "gained": 0,
                                     "spawned": {"row": 0, "col": 3, "value": 2}, "merges": []})
        view = self.game.public(data)
        self.assertEqual(view["legal_actions"], ["down", "right"])
        self.assertTrue(view["undo_available"])
        before = copy.deepcopy(data)
        for invalid in ("left", "up", '{"direction":"left"}', "ArrowUp", "w", "左"):
            with self.subTest(invalid=invalid):
                rng = StubRng()
                turn = self.game.advance(data, invalid, rng)
                self.assertEqual(data, before)
                self.assertEqual(rng.calls, 0)
                self.assertFalse(turn.finished)
                self.assertIn("滑不动", turn.facts)
                self.assertEqual(self.game.public(data), view)
        # A listed direction changes the board exactly once.
        rng = StubRng(rolls=[0.5], picks=[0])
        turn = self.game.advance(data, "right", rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"], 4)
        self.assertEqual(data["last_move"]["direction"], "right")
        self.assertEqual(len(data["history"]), 2)
        self.assertEqual(rng.calls, 2)

    def test_full_board_only_allows_directions_with_a_merge(self):
        dead = [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [4, 2, 4, 2]]
        data = self.state(dead, score=40, moves=9)
        view = self.game.public(data)
        self.assertEqual(view["legal_actions"], [])
        before = copy.deepcopy(data)
        for direction in DIRECTIONS:
            rng = StubRng()
            turn = self.game.advance(data, direction, rng)
            self.assertEqual(data, before)
            self.assertEqual(rng.calls, 0)
            self.assertFalse(turn.finished)
            self.assertIn("滑不动", turn.facts)
        full_merge = [[2, 2, 4, 8], [4, 8, 16, 32], [8, 16, 32, 64], [16, 32, 64, 128]]
        view = self.game.public(self.state(full_merge))
        self.assertEqual(view["legal_actions"], ["left", "right"])

    # ------------------------------------------------------------------ spawning
    def test_spawn_value_threshold_position_and_only_on_valid_moves(self):
        board = [[2, 0, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]]
        data = self.state(board)
        rng = StubRng(rolls=[0.0999], picks=[2])
        self.game.advance(data, "right", rng)
        # Sliding right puts the tile at (0, 3); empties start (0, 0), (0, 1), (0, 2), ...
        self.assertEqual(data["last_move"]["spawned"], {"row": 0, "col": 2, "value": 4})
        self.assertEqual(data["board"][0], [0, 0, 4, 2])
        self.assertEqual(rng.calls, 2)
        data = self.state(board)
        rng = StubRng(rolls=[0.1], picks=[2])
        self.game.advance(data, "right", rng)
        self.assertEqual(data["last_move"]["spawned"], {"row": 0, "col": 2, "value": 2})
        self.assertEqual(data["board"][0], [0, 0, 2, 2])
        # An invalid direction never rolls the RNG or spawns a tile.
        data = self.state(board)
        rng = StubRng(rolls=[0.05], picks=[0])
        self.game.advance(data, "left", rng)
        self.assertEqual(rng.calls, 0)
        self.assertEqual(data["board"], board)
        self.assertIsNone(data["last_move"])

    def test_spawn_distribution_is_roughly_ninety_ten(self):
        rng = random.Random(2048)
        fours = twos = 0
        for _ in range(500):
            data = self.state([[2, 0, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]])
            turn = self.game.advance(data, "right", rng)
            self.assertFalse(turn.finished)
            spawned = data["last_move"]["spawned"]
            self.assertIn(spawned["value"], (2, 4))
            self.assertEqual(data["board"][spawned["row"]][spawned["col"]], spawned["value"])
            if spawned["value"] == 4:
                fours += 1
            else:
                twos += 1
        self.assertEqual(fours + twos, 500)
        self.assertGreater(twos, fours * 3)
        self.assertGreater(fours, 20)
        self.assertLess(fours, 90)

    # ------------------------------------------------------------------ undo
    def test_undo_restores_the_previous_state_and_is_limited(self):
        data = self.state([[2, 0, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]])
        rng = random.Random(5)
        snapshots = [self.snapshot(data)]
        for step in range(7):
            legal = self.game.public(data)["legal_actions"]
            self.assertTrue(legal, f"no legal move before step {step}")
            direction = legal[step % len(legal)]
            turn = self.game.advance(data, direction, rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data["moves"], step + 1)
            snapshots.append(self.snapshot(data))
        self.assertEqual(len(data["history"]), 5)
        view = self.game.public(data)
        self.assertTrue(view["undo_available"])
        best_before = view["best_score"]
        for step in range(5):
            with self.subTest(undo=step + 1):
                rng_undo = StubRng()
                turn = self.game.advance(data, {"action": "undo"}, rng_undo)
                self.assertFalse(turn.finished)
                self.assertEqual(rng_undo.calls, 0)
                restored = snapshots[6 - step]
                view = self.game.public(data)
                self.assertEqual(view["board"], restored["board"])
                self.assertEqual(view["score"], restored["score"])
                self.assertEqual(view["moves"], restored["moves"])
                self.assertEqual(view["last_move"]["action"], "undo")
                self.assertEqual(view["best_score"], best_before)
        view = self.game.public(data)
        self.assertEqual(view["moves"], 2)
        self.assertFalse(view["undo_available"])
        self.assertEqual(data["history"], [])
        before = copy.deepcopy(data)
        turn = self.game.advance(data, "undo", StubRng())
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("没有可以撤销", turn.facts)

    def test_undo_accepts_several_input_spellings_and_restores_scores(self):
        original = [[8, 8, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]]
        base = self.state(original)
        self.game.advance(base, "left", StubRng())
        self.assertEqual(base["score"], 16)
        self.assertEqual(base["moves"], 1)
        moved_board = copy.deepcopy(base["board"])
        for form in ("undo", "U", "撤销", "悔棋", "撤回", "撤销上一步",
                     '{"action":"undo"}', '{"type":"undo"}', '{"undo":true}',
                     {"action": "undo"}, {"undo": True}):
            with self.subTest(form=form):
                data = copy.deepcopy(base)
                rng = StubRng()
                turn = self.game.advance(data, form, rng)
                self.assertFalse(turn.finished)
                self.assertEqual(rng.calls, 0)
                self.assertEqual(data["moves"], 0)
                self.assertEqual(data["score"], 0)
                self.assertEqual(data["board"], original)
                self.assertNotEqual(data["board"], moved_board)
                self.assertEqual(data["last_move"]["action"], "undo")
                self.assertFalse(self.game.public(data)["undo_available"])

    # ------------------------------------------------------------------ endings
    def test_reaching_2048_wins_with_puzzle_win(self):
        board = [[1024, 1024, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]]
        data, turn = self.play(board, "left", score=100, moves=4, best_score=100)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["over"], "won")
        self.assertEqual(data["score"], 100 + 2048)
        self.assertEqual(data["last_move"]["gained"], 2048)
        self.assertFalse(turn.generated is False)
        view = self.game.public(data)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["max_tile"], 2048)
        self.assertEqual(view["score"], 2148)
        self.assertEqual(view["best_score"], 2148)
        self.assertEqual(view["legal_actions"], [])
        self.assertFalse(view["undo_available"])
        self.assertEqual(data["last_move"]["spawned"]["row"], 0)
        self.assertEqual(data["last_move"]["spawned"]["col"], 1)
        # Below the target the game keeps going.
        data, turn = self.play([[512, 512, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]], "left")
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        view = self.game.public(data)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["max_tile"], 1024)
        self.assertTrue(view["legal_actions"])

    def test_win_takes_priority_over_a_board_that_also_has_no_moves(self):
        board = [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [1024, 1024, 2, 4]]
        data = self.state(board)
        # After sliding left the only empty cell is (3, 3); a 2 there leaves a
        # full board with no adjacent equal pair, so both win and loss apply.
        rng = StubRng(rolls=[0.5], picks=[0])
        turn = self.game.advance(data, "left", rng)
        self.assertEqual(data["board"], [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [2048, 2, 4, 2]])
        self.assertEqual(data["last_move"]["spawned"], {"row": 3, "col": 3, "value": 2})
        self.assertEqual(self.game.public(data)["legal_actions"], [])
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["over"], "won")

    def test_no_legal_move_after_spawn_ends_with_puzzle_over(self):
        board = [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [2, 4, 2, 0]]
        data = self.state(board, score=12, moves=5, best_score=30)
        # Sliding right moves row 3 to [0, 2, 4, 2]; a spawned 4 at (3, 0)
        # completes the checkerboard, leaving no adjacent equal pair.
        rng = StubRng(rolls=[0.05], picks=[0])
        turn = self.game.advance(data, "right", rng)
        self.assertEqual(data["board"], [[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [4, 2, 4, 2]])
        self.assertEqual(data["last_move"]["spawned"], {"row": 3, "col": 0, "value": 4})
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_over")
        self.assertEqual(data["over"], "lost")
        view = self.game.public(data)
        self.assertEqual(view["status"], "lost")
        self.assertEqual(view["legal_actions"], [])
        self.assertFalse(view["undo_available"])
        self.assertEqual((view["score"], view["best_score"], view["moves"]), (12, 30, 6))
        # The same slide is not over when the spawned tile is a 2.
        data = self.state(board)
        turn = self.game.advance(data, "right", StubRng(rolls=[0.5], picks=[0]))
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data["over"], "")
        self.assertTrue(self.game.public(data)["legal_actions"])

    def test_concede_ends_with_stopped_and_finished_positions_ignore_inputs(self):
        data = self.state([[2, 0, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]], score=8, moves=2)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertTrue(turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["legal_actions"], [])
        self.assertFalse(view["undo_available"])
        for over in ("won", "lost", "stopped"):
            for direction in ("left", "right", "up", "down", "undo", "???"):
                with self.subTest(over=over, direction=direction):
                    finished = self.state([[1024, 1024, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]],
                                          over=over, history=[{"board": empty_board(), "score": 0, "moves": 0}])
                    before = copy.deepcopy(finished)
                    rng = StubRng()
                    result = self.game.advance(finished, direction, rng)
                    self.assertEqual(finished, before)
                    self.assertEqual(rng.calls, 0)
                    self.assertFalse(result.finished)
                    self.assertTrue(result.facts)

    # ------------------------------------------------------------------ public view
    def test_public_view_is_an_explicit_whitelist_and_isolated_from_private_state(self):
        board = [[8, 8, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]]
        data, _ = self.play(board, "left", score=4, moves=1, best_score=4)
        data["secret"] = "TOP_SECRET"
        data["rng_state"] = "RNG_SENTINEL"
        data["seed"] = 123456
        data["history"].append({"board": [[1, 2, 3, 4]] * 4, "note": "HISTORY_SENTINEL"})
        view = self.game.public(data)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(set(view["last_move"]), {"action", "direction", "gained", "spawned", "merges"})
        self.assertEqual(set(view["last_move"]["spawned"]), {"row", "col", "value"})
        self.assertEqual(len(view["board"]), 4)
        self.assertTrue(all(len(row) == 4 for row in view["board"]))
        self.assertTrue(all(type(value) is int and value >= 0 for row in view["board"] for value in row))
        self.assertTrue(view["undo_available"])
        self.assertEqual(view["last_move"]["direction"], "left")
        self.assertEqual(view["last_move"]["gained"], 16)
        dumped = json.dumps(view, ensure_ascii=False)
        for sentinel in ("TOP_SECRET", "RNG_SENTINEL", "HISTORY_SENTINEL", "123456"):
            self.assertNotIn(sentinel, dumped)
        self.assertNotIn("history", dumped)
        self.assertNotIn("rng", dumped.lower())
        # Mutating the returned projection cannot reach the private rules state.
        private = copy.deepcopy(data)
        view["board"][0][0] = 99999
        view["board"][1][1] = 777
        view["last_move"]["gained"] = -1
        view["last_move"]["spawned"]["value"] = 4096
        view["last_move"]["merges"].append({"row": 3, "col": 3, "value": 8})
        view["legal_actions"].append("left")
        view["undo_available"] = False
        self.assertEqual(data, private)
        # Corrupt or empty rule state never crashes the projection.
        for corrupted in (None, {}, [], "junk", {"board": "bad"}):
            safe = self.game.public(corrupted)
            self.assertEqual(set(safe), PUBLIC_KEYS)
            self.assertEqual(safe["score"], 0)
            self.assertEqual(safe["target"], 2048)

    def test_restart_only_trusts_best_score_from_previous_view(self):
        board = [[8, 8, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]]
        data, _ = self.play(board, "left", score=10, moves=2, best_score=12)
        self.assertEqual((data["score"], data["best_score"]), (26, 26))
        view = self.game.public(data)
        fresh = self.game.public(self.game.restart({}, random.Random(9), view))
        self.assertEqual(fresh["best_score"], 26)
        self.assertEqual(fresh["score"], 0)
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["target"], 2048)
        self.assertEqual(fresh["status"], "playing")
        self.assertFalse(fresh["undo_available"])
        self.assertIsNone(fresh["last_move"])
        tiles = [value for row in fresh["board"] for value in row if value]
        self.assertEqual(len(tiles), 2)
        self.assertTrue(all(value in (2, 4) for value in tiles))
        self.assertTrue(fresh["legal_actions"])
        forged = {"best_score": 512, "score": 99999, "moves": 888, "target": 4, "over": "won",
                  "board": [[2048] * 4 for _ in range(4)], "history": [{"board": [[2] * 4 for _ in range(4)]}],
                  "undo_available": True, "legal_actions": ["left"], "status": "won",
                  "last_move": {"direction": "left", "gained": 99999, "spawned": None}}
        restarted = self.game.restart({}, random.Random(10), forged)
        fresh = self.game.public(restarted)
        self.assertEqual(fresh["best_score"], 512)
        self.assertEqual(fresh["score"], 0)
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["target"], 2048)
        self.assertEqual(fresh["status"], "playing")
        self.assertEqual(len([value for row in fresh["board"] for value in row if value]), 2)
        self.assertLessEqual(fresh["max_tile"], 4)
        self.assertFalse(fresh["undo_available"])
        self.assertIsNone(fresh["last_move"])
        self.assertEqual(restarted["over"], "")
        self.assertEqual(restarted["history"], [])
        for bad in (None, "junk", [], {}, {"best_score": "999"}, {"best_score": True},
                    {"best_score": -50}, {"best_score": 3.5}, {"best_score": None}):
            with self.subTest(previous_view=bad):
                fresh = self.game.public(self.game.restart({}, random.Random(3), bad))
                self.assertEqual(fresh["best_score"], 0)

    # ------------------------------------------------------------------ input tolerance
    def test_garbage_inputs_never_crash_or_advance_the_game(self):
        board = [[2, 0, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]]
        state = self.state(board, score=12, moves=3, best_score=20,
                           history=[{"board": empty_board(), "score": 0, "moves": 0}],
                           last_move={"action": "move", "direction": "right", "gained": 0,
                                      "spawned": {"row": 0, "col": 3, "value": 2}, "merges": []})
        before = copy.deepcopy(state)
        garbage = [
            "", "   ", "hello", "left right", "leftish", "up down", "{}", "[]", "null", "true",
            "false", "0", "12", '"garbage"', "{bad json", "向左转", "撤销全部", "\x00", "😀", "ＬＥＦＴ",
            '{"direction": null}', '{"direction": ["left"]}', '{"direction": 1}',
            '{"direction": true}', '{"action": "reset"}', '{"undo": false}',
            '{"move": {"direction": []}}', '{"direction": "left"', '{"undo": "true"}',
            None, True, False, 0, 1, 2.5, [], ["left"], ["undo"], {},
            {"direction": []}, {"direction": None}, {"direction": 2}, {"action": "reset"},
            {"undo": "yes"}, {"undo": 1}, {"move": True}, {"x": 1, "y": 2}, object(), b"left",
        ]
        for text in garbage:
            with self.subTest(text=repr(text)):
                rng = StubRng()
                turn = self.game.advance(state, text, rng)
                self.assertEqual(state, before)
                self.assertEqual(rng.calls, 0)
                self.assertFalse(turn.finished)
                self.assertEqual(turn.outcome, "")
                self.assertTrue(turn.facts)
        self.assertEqual(self.game.public(state), self.game.public(before))
        # Corrupted rule state also yields a safe refusal instead of an exception.
        for corrupted in (None, [], {}, {"board": None}, {"board": [[0] * 3]},
                          {"board": [[0] * 4 for _ in range(4)]}, {"board": "bad"}):
            turn = self.game.advance(corrupted, "left", StubRng())
            self.assertFalse(turn.finished)
            self.assertTrue(turn.facts)
        # The same state still accepts a legal move afterwards.
        turn = self.game.advance(state, "right", StubRng(rolls=[0.5], picks=[0]))
        self.assertFalse(turn.finished)
        self.assertEqual(state["moves"], 4)

    def test_plain_aliases_json_and_objects_are_all_understood(self):
        board = [[0, 0, 0, 0], [0, 2, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]
        cases = [
            ("left", "left"), ("LEFT", "left"), (" left ", "left"), ("ArrowLeft", "left"),
            ("a", "left"), ("A", "left"), ("左", "left"), ("向左", "left"), ("←", "left"),
            ("向左滑", "left"), ("left", "left"),
            ({"direction": "left"}, "left"), ({"dir": "left"}, "left"), ({"move": "left"}, "left"),
            ('{"direction":"left"}', "left"), ('{"dir":"LEFT"}', "left"), ('{"move":"left"}', "left"),
            ('{"action":"move","direction":"left"}', "left"), ('{"key":"ArrowLeft"}', "left"),
            ('{"move":{"direction":"left"}}', "left"), ('"left"', "left"),
            ("right", "right"), ("d", "right"), ("D", "right"), ("ArrowRight", "right"),
            ("右", "right"), ("向右", "right"), ("→", "right"), ("向右滑", "right"),
            ('{"direction":"right"}', "right"),
            ("up", "up"), ("w", "up"), ("W", "up"), ("ArrowUp", "up"), ("↑", "up"),
            ("上", "up"), ("向上", "up"), ('{"direction":"up"}', "up"),
            ("down", "down"), ("s", "down"), ("ArrowDown", "down"), ("↓", "down"),
            ("下", "down"), ("向下", "down"), ('{"direction":"down"}', "down"),
        ]
        for text, expected in cases:
            with self.subTest(text=repr(text)):
                data = self.state(board)
                rng = StubRng()
                turn = self.game.advance(data, text, rng)
                self.assertFalse(turn.finished)
                self.assertEqual(data["moves"], 1)
                self.assertEqual(data["last_move"]["direction"], expected)
                self.assertEqual(rng.calls, 2)
                self.assertNotEqual(data["board"], board)

    # ------------------------------------------------------------------ hints and chat helpers
    def test_hint_never_mutates_state_and_suggests_a_legal_move(self):
        board = [[2, 4, 0, 0], [4, 2, 0, 0], [0, 0, 8, 16], [0, 0, 16, 8]]
        data = self.state(board, score=28, moves=6, best_score=40)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.facts)
        suggested = [direction for direction in DIRECTIONS if DIRECTION_LABELS[direction] in turn.facts]
        self.assertEqual(len(suggested), 1)
        self.assertIn(suggested[0], self.game.public(data)["legal_actions"])
        trial = copy.deepcopy(data)
        result = self.game.advance(trial, suggested[0], StubRng())
        self.assertFalse(result.finished)
        self.assertEqual(trial["moves"], 7)
        # A winning move is recommended and still leaves the state untouched.
        data = self.state([[1024, 1024, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]])
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertEqual(data, before)
        self.assertIn("2048", turn.facts)
        self.assertIn("向左", turn.facts)
        self.assertIn("赢", turn.facts)
        self.assertEqual(data["over"], "")
        # Dead and finished positions are explained without changing anything.
        dead = self.state([[2, 4, 2, 4], [4, 2, 4, 2], [2, 4, 2, 4], [4, 2, 4, 2]])
        before = copy.deepcopy(dead)
        turn = self.game.hint(dead)
        self.assertEqual(dead, before)
        self.assertIn("滑不动", turn.facts)
        for over in ("won", "lost", "stopped"):
            finished = self.state([[1024, 1024, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]], over=over)
            before = copy.deepcopy(finished)
            turn = self.game.hint(finished)
            self.assertEqual(finished, before)
            self.assertTrue(turn.facts)
            self.assertFalse(turn.finished)

    def test_hint_prefers_safe_directions_on_random_boards(self):
        rng = random.Random(42)
        for index in range(120):
            fill = 1.0 if index % 4 == 0 else 0.94 if index % 4 == 1 else 0.78 if index % 4 == 2 else 0.6
            board = random_board(rng, fill=fill, values=(2, 4, 8, 16, 32, 64))
            data = self.state(board)
            before = copy.deepcopy(data)
            turn = self.game.hint(data)
            self.assertEqual(data, before)
            legal = [direction for direction in DIRECTIONS if reference_slide(board, direction) != board]
            if not legal:
                self.assertIn("滑不动", turn.facts)
                continue
            chosen = [direction for direction in DIRECTIONS if DIRECTION_LABELS[direction] in turn.facts]
            self.assertEqual(len(chosen), 1, turn.facts)
            self.assertIn(chosen[0], legal)

            def is_safe(direction):
                after = reference_slide(board, direction)
                empties = [(row, col) for row in range(SIZE) for col in range(SIZE) if not after[row][col]]
                if not empties:
                    return False
                if len(empties) > 1:
                    return True
                row, col = empties[0]
                for value in (2, 4):
                    probe = copy.deepcopy(after)
                    probe[row][col] = value
                    if not any(reference_slide(probe, other) != probe for other in DIRECTIONS):
                        return False
                return True

            safe = [direction for direction in legal if is_safe(direction)]
            if safe:
                self.assertIn(chosen[0], safe, f"picked an unsafe direction on {board}: {turn.facts}")

    def test_scene_details_and_describe_action_feed_chat_in_chinese(self):
        board = [[8, 8, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]]
        data, _ = self.play(board, "left")
        view = self.game.public(data)
        details = self.game.scene_details(view)
        self.assertEqual(details["score"], 16)
        self.assertEqual(details["best_score"], 16)
        self.assertEqual(details["moves"], 1)
        self.assertEqual(details["max_tile"], 16)
        self.assertEqual(details["target"], 2048)
        self.assertEqual(details["progress"], "16/2048")
        self.assertTrue(details["undo_available"])
        self.assertIn("向左", details["last_move"])
        self.assertIn("合并得 16 分", details["last_move"])
        self.assertIn("新出现 2", details["last_move"])
        self.assertIn("向右", details["legal_actions"])
        self.game.advance(data, "undo", StubRng())
        details = self.game.scene_details(self.game.public(data))
        self.assertIn("撤销", details["last_move"])
        self.assertFalse(details["undo_available"])
        for empty in ({}, None, [], "junk", {"score": "x", "moves": True, "target": None,
                                             "max_tile": -3, "legal_actions": "left", "last_move": []}):
            safe = self.game.scene_details(empty)
            self.assertIsInstance(safe, dict)
            for key in ("score", "moves", "max_tile", "target", "best_score"):
                self.assertIn(key, safe)
            self.assertEqual(safe["score"], 0)
            self.assertEqual(safe["target"], 2048)
        pre_move = self.state([[2, 0, 0, 0], EMPTY[1][:], EMPTY[2][:], EMPTY[3][:]])
        self.assertIn("向左", self.game.describe_action(pre_move, "left"))
        self.assertIn("滑不动", self.game.describe_action(pre_move, "left"))
        self.assertNotIn("滑不动", self.game.describe_action(pre_move, "right"))
        self.assertIn("向右", self.game.describe_action(pre_move, '{"direction":"right"}'))
        self.assertIn("向下", self.game.describe_action(pre_move, {"dir": "down"}))
        self.assertIn("撤销", self.game.describe_action(pre_move, '{"action":"undo"}'))
        self.assertIn("无法识别", self.game.describe_action(pre_move, "???"))
        self.assertIn("向右", self.game.describe_action({}, "right"))
        self.assertRegex(self.game.describe_action(pre_move, {"bad": 1}), r"[\u4e00-\u9fff]")


if __name__ == "__main__":
    unittest.main()
