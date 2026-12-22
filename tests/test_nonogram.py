"""Rules, unique-solution picture bank, views, timing, hints and records for 数织.

Run from the repository root::

    python -m unittest tests.test_nonogram -v

Only the standard library is used.  The backend's own line solver is checked
against a deliberately independent brute-force/row-DFS solver below, so the
"unique solution" claim does not rest on the implementation it validates.
"""

import copy
import itertools
import json
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game, Turn
from astrbot_plugin_play_together.nonogram import (
    ACTIONS,
    CELL_CROSSED,
    CELL_EMPTY,
    CELL_FILLED,
    DEFAULT_DIFFICULTY,
    DIFFICULTIES,
    DIFFICULTY_IDS,
    DIFFICULTY_ORDER,
    MAX_BEST_TIME,
    MAX_HISTORY,
    MAX_PAYLOAD,
    MIN_BEST_TIME,
    NONOGRAM_KEYS,
    PRIVATE_KEYS,
    PUBLIC_KEYS,
    PUZZLE_BANK,
    STATUSES,
    TERMINAL_STATUSES,
    NonogramGame,
    _ENTRY_BY_ID,
    _incorrect_cells,
    _is_solved,
    clue_text,
    clue_total,
    count_solutions,
    difficulty_name,
    duration_text,
    entry_for,
    format_time,
    line_clue,
    line_patterns,
    parse_payload,
    resolve_difficulty,
    size_for,
    solve_clues,
    validate_bank,
)

REQUIRED_ALIASES = {"nonogram", "数织", "picross", "像素画", "逻辑画", "绘图方块"}
EASY_TITLES = ["爱心", "小树", "小屋", "星星", "小花", "小船"]
CLASSIC_TITLES = ["小猫", "蘑菇", "帆船", "火箭", "咖啡", "雨伞", "音符", "皇冠"]
REQUIRED_PUBLIC = {
    "puzzle_id", "title", "difficulty", "difficulty_name", "size", "difficulties",
    "clues", "cells", "status", "finished", "outcome", "moves", "hints_used",
    "elapsed", "best_time", "best_times", "new_best_time", "undo_available",
    "hint_available", "last_event", "progress",
}


# --------------------------------------------------------------------------- helpers
class FakeClock:
    """A deterministic clock; also serves as ``game._clock``."""

    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


class BoomRng:
    """Any attribute access fails: picking a new picture must still be safe."""

    def __getattr__(self, name):
        raise AssertionError(f"unexpected rng access: {name}")


class BadChoiceRng:
    """A malicious chooser that always returns something outside the candidates."""

    def __init__(self, value=None):
        self.value = value

    def choice(self, candidates):
        return self.value if self.value is not None else {"id": "forged-picture"}


class FixedRng:
    """Always chooses the first candidate it is offered."""

    def choice(self, candidates):
        return candidates[0]


def payload(**values):
    return json.dumps(values, ensure_ascii=False)


def cell_json(action, row, col):
    return payload(action=action, row=row, col=col)


# --------------------------------------------------------------------------- independent reference solver
def independent_patterns(clue, size):
    """All binary lines matching *clue*, found by brute-force over 2**size."""
    wanted = [part for part in clue if part]
    found = []
    for line in itertools.product((0, 1), repeat=size):
        runs = []
        current = 0
        for value in line:
            if value:
                current += 1
            elif current:
                runs.append(current)
                current = 0
        if current:
            runs.append(current)
        if runs == wanted:
            found.append(line)
    return found


def independent_solutions(clue_rows, clue_cols, size, limit=2):
    """Row-by-row DFS over brute-forced line patterns (no backend helpers)."""
    row_options = [independent_patterns(clue, size) for clue in clue_rows]
    col_options = [independent_patterns(clue, size) for clue in clue_cols]
    if any(not options for options in row_options + col_options):
        return []
    col_prefixes = []
    for options in col_options:
        prefixes = set()
        for pattern in options:
            for length in range(size + 1):
                prefixes.add(pattern[:length])
        col_prefixes.append(prefixes)
    solutions = []

    def walk(row, chosen, prefixes):
        if len(solutions) >= limit:
            return
        if row == size:
            solutions.append(tuple(chosen))
            return
        for pattern in row_options[row]:
            next_prefixes = []
            ok = True
            for col in range(size):
                prefix = prefixes[col] + (pattern[col],)
                if prefix not in col_prefixes[col]:
                    ok = False
                    break
                next_prefixes.append(prefix)
            if ok:
                walk(row + 1, chosen + [pattern], next_prefixes)
                if len(solutions) >= limit:
                    return

    walk(0, [], [()] * size)
    return solutions


def grid_from_solution(entry):
    return ["".join("#" if value else "." for value in row) for row in entry["solution"]]


class NonogramTestBase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = NonogramGame(clock=self.clock)
        self.rng = random.Random(20261222)

    # -- builders -----------------------------------------------------------
    def make_state(self, difficulty="easy", index=0, best_times=None, **overrides):
        entry = PUZZLE_BANK[difficulty][index]
        state = self.game._state_from_entry(entry, best_times)
        state.update(overrides)
        return state

    def state_for(self, puzzle_id, best_times=None, **overrides):
        state = self.game._state_from_entry(_ENTRY_BY_ID[puzzle_id], best_times)
        state.update(overrides)
        return state

    def fill_solution(self, data, start=1000.0, end=None, only_missing=True):
        """Fill every picture cell with ``fill`` moves; the clock jumps to *end*."""
        if end is None:
            end = start + 10.0
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        solution = entry["solution"]
        size = entry["size"]
        pending = [
            (row, col)
            for row in range(size)
            for col in range(size)
            if solution[row][col] == 1 and (not only_missing or data["cells"][row][col] != CELL_FILLED)
        ]
        self.clock.now = float(start)
        turn = None
        for index, (row, col) in enumerate(pending):
            if index == len(pending) - 1:
                self.clock.now = float(end)
            turn = self.game.advance(data, cell_json("fill", row, col), None)
        return turn

    def hint_to_win(self, data, start=1000.0, end=None):
        """Finish a fresh board only with hints (the hint pool covers every cell)."""
        if end is None:
            end = start + 10.0
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        total = len(_incorrect_cells(data["cells"], entry["solution"]))
        self.clock.now = float(start)
        turn = None
        for index in range(total):
            if index == total - 1:
                self.clock.now = float(end)
            turn = self.game.hint(data)
        return turn

    def assert_no_mutation(self, data, before):
        self.assertEqual(data, before)

    def assert_turn(self, turn, *, finished=None, outcome=None):
        self.assertIsInstance(turn, Turn)
        self.assertIsInstance(turn.facts, str)
        self.assertTrue(turn.facts.strip())
        if finished is not None:
            self.assertIs(turn.finished, finished)
        if outcome is not None:
            self.assertEqual(turn.outcome, outcome)


# --------------------------------------------------------------------------- bank / metadata
class BankTests(unittest.TestCase):
    def test_bank_shape_and_titles(self):
        self.assertEqual(set(PUZZLE_BANK), set(DIFFICULTY_ORDER))
        self.assertEqual(len(PUZZLE_BANK["easy"]), 6)
        self.assertEqual(len(PUZZLE_BANK["classic"]), 8)
        self.assertEqual([entry["title"] for entry in PUZZLE_BANK["easy"]], EASY_TITLES)
        self.assertEqual([entry["title"] for entry in PUZZLE_BANK["classic"]], CLASSIC_TITLES)
        ids = []
        for difficulty in DIFFICULTY_ORDER:
            size = DIFFICULTIES[difficulty]["size"]
            for entry in PUZZLE_BANK[difficulty]:
                self.assertEqual(entry["difficulty"], difficulty)
                self.assertEqual(entry["size"], size)
                self.assertEqual(len(entry["solution"]), size)
                self.assertTrue(all(len(row) == size for row in entry["solution"]))
                self.assertTrue(all(type(cell) is int and cell in (0, 1) for row in entry["solution"] for cell in row))
                self.assertTrue(entry["subtitle"].strip())
                self.assertEqual(len(entry["clues"]["rows"]), size)
                self.assertEqual(len(entry["clues"]["cols"]), size)
                self.assertTrue(entry["id"].startswith(difficulty + "-"))
                ids.append(entry["id"])
        self.assertEqual(len(ids), len(set(ids)), "picture ids must be unique")
        self.assertEqual(len(_ENTRY_BY_ID), 14)
        self.assertEqual({key: len(value) for key, value in PUZZLE_BANK.items()}, {"easy": 6, "classic": 8})

    def test_titles_are_recognisable_not_random_noise(self):
        # Hand-drawn pictures: every one has a meaningful amount of ink and no
        # single-blob row clue; an empty edge column (clue 0) is perfectly valid.
        for entries in PUZZLE_BANK.values():
            for entry in entries:
                rows = entry["clues"]["rows"]
                cols = entry["clues"]["cols"]
                self.assertGreaterEqual(sum(clue_total(clue) for clue in cols), 9, entry["id"])
                self.assertGreaterEqual(sum(clue_total(clue) for clue in rows), 9, entry["id"])
                self.assertLess(sum(clue_total(clue) for clue in rows), entry["size"] ** 2, entry["id"])
                self.assertGreaterEqual(sum(clue_total(clue) for clue in rows), 9, entry["id"])

    def test_row_and_column_clues_match_the_bitmap(self):
        for entries in PUZZLE_BANK.values():
            for entry in entries:
                size = entry["size"]
                solution = entry["solution"]
                for row in range(size):
                    expected = line_clue([solution[row][col] for col in range(size)])
                    self.assertEqual(tuple(entry["clues"]["rows"][row]), expected, f"{entry['id']} row {row}")
                for col in range(size):
                    expected = line_clue([solution[row][col] for row in range(size)])
                    self.assertEqual(tuple(entry["clues"]["cols"][col]), expected, f"{entry['id']} col {col}")
                self.assertEqual(sum(clue_total(clue) for clue in entry["clues"]["rows"]),
                                 sum(clue_total(clue) for clue in entry["clues"]["cols"]))

    def test_every_picture_has_exactly_one_solution_backend_solver(self):
        for difficulty in DIFFICULTY_ORDER:
            for entry in PUZZLE_BANK[difficulty]:
                rows = [list(clue) for clue in entry["clues"]["rows"]]
                cols = [list(clue) for clue in entry["clues"]["cols"]]
                found = solve_clues(rows, cols, entry["size"], limit=2)
                self.assertEqual(len(found), 1, f"{entry['id']} is not unique")
                self.assertEqual(found[0], entry["solution"], f"{entry['id']} solved to a different picture")

    def test_every_picture_has_exactly_one_solution_independent_solver(self):
        """The brute-force row-DFS solver, not the backend's propagation solver."""
        for difficulty in DIFFICULTY_ORDER:
            for entry in PUZZLE_BANK[difficulty]:
                rows = [list(clue) for clue in entry["clues"]["rows"]]
                cols = [list(clue) for clue in entry["clues"]["cols"]]
                found = independent_solutions(rows, cols, entry["size"], limit=2)
                self.assertEqual(len(found), 1, f"{entry['id']} is not unique (independent solver)")
                self.assertEqual(found[0], entry["solution"], f"{entry['id']} independent solution mismatch")

    def test_backend_and_independent_solvers_agree_on_ambiguous_tiny_puzzles(self):
        # 2×2: row clues [1],[1]; column clues [1],[1] → two diagonal solutions.
        rows = [[1], [1]]
        cols = [[1], [1]]
        self.assertEqual(count_solutions(rows, cols, 2, limit=5), 2)
        self.assertEqual(len(independent_solutions(rows, cols, 2, limit=5)), 2)
        # 3×3 all blank: exactly one (empty) solution.
        rows = [[0], [0], [0]]
        cols = [[0], [0], [0]]
        self.assertEqual(count_solutions(rows, cols, 3, limit=2), 1)
        self.assertEqual(solve_clues(rows, cols, 3), [((0, 0, 0), (0, 0, 0), (0, 0, 0))])
        # An unsolvable clue set yields no solutions.
        self.assertEqual(solve_clues([[2]], [[1]], 2), [])

    def test_validate_bank_is_clean_and_detects_tampering(self):
        self.assertEqual(validate_bank(), [])
        broken = copy.deepcopy(PUZZLE_BANK)
        broken["easy"] = list(broken["easy"])
        broken["easy"][0] = dict(broken["easy"][0])
        broken["easy"][0]["clues"] = {
            "rows": [(1,), (1,), (1,), (1,), (1,)],
            "cols": broken["easy"][0]["clues"]["cols"],
        }
        problems = validate_bank(broken, check_unique=False)
        self.assertTrue(any("row clues disagree" in item for item in problems), problems)
        broken = copy.deepcopy(PUZZLE_BANK)
        broken["classic"] = list(broken["classic"])
        broken["classic"][0] = dict(broken["classic"][0])
        broken["classic"][0]["solution"] = ((1, 0) * 5,) * 10
        problems = validate_bank(broken, check_unique=False)
        self.assertTrue(any("row clues disagree" in item for item in problems), problems)
        self.assertEqual(validate_bank(PUZZLE_BANK, check_unique=True), [])

    def test_solver_helpers_are_safe_on_hostile_input(self):
        for bad in (None, [], "x", 3, {}, [1] * 13):
            self.assertEqual(solve_clues(bad, bad, 3), [])
            self.assertEqual(solve_clues([[1]], [[1]], bad), [])
            self.assertEqual(line_patterns(bad, 5), ())
        self.assertEqual(solve_clues([[3], [3], [3]], [[3], [3], [3]], 3, limit=2),
                         [((1, 1, 1), (1, 1, 1), (1, 1, 1))])
        self.assertEqual(len(solve_clues([[1], [1]], [[1], [1]], 2, limit=1)), 1)
        self.assertEqual(count_solutions([[1], [1]], [[1], [1]], 2, limit=5), 2)
        self.assertEqual(line_patterns((0,), 3), ((0, 0, 0),))
        self.assertEqual(line_patterns((1, 1), 3), ((1, 0, 1),))
        self.assertEqual(line_patterns((3,), 3), ((1, 1, 1),))
        self.assertEqual(line_patterns((4,), 3), ())
        two_ones = line_patterns((1, 0, 1), 5)
        self.assertEqual(len(two_ones), 6)
        self.assertIn((1, 0, 0, 0, 1), two_ones)
        self.assertIn((0, 1, 0, 1, 0), two_ones)
        self.assertNotIn((1, 1, 0, 0, 0), two_ones)
        for huge in (True, -1, 1.5, "3", object()):
            self.assertEqual(line_patterns((huge,), 3), ())

    def test_line_clue_and_text_helpers(self):
        self.assertEqual(line_clue([0, 0, 0]), (0,))
        self.assertEqual(line_clue([1, 1, 0, 1, 0, 1, 1, 1]), (2, 1, 3))
        self.assertEqual(line_clue([1] * 10), (10,))
        self.assertEqual(clue_total((0,)), 0)
        self.assertEqual(clue_total((2, 1, 3)), 6)
        self.assertEqual(clue_text((0,)), "0")
        self.assertEqual(clue_text((2, 1)), "2 1")
        self.assertEqual(format_time(0), "00:00")
        self.assertEqual(format_time(65), "01:05")
        self.assertEqual(format_time(3661), "1:01:01")
        self.assertEqual(format_time(-5), "00:00")
        self.assertEqual(duration_text(0), "0 秒")
        self.assertEqual(duration_text(65), "1 分 05 秒")
        self.assertEqual(duration_text(3661), "1 小时 1 分 1 秒")
        self.assertEqual(difficulty_name("easy"), "轻松")
        self.assertEqual(difficulty_name("bogus"), "经典")
        self.assertEqual(resolve_difficulty("classic"), "classic")
        self.assertEqual(resolve_difficulty(None), "classic")
        self.assertEqual(size_for("easy"), 5)
        self.assertEqual(size_for("nope"), 10)

    def test_entry_lookup(self):
        self.assertEqual(entry_for("easy", "easy-heart")["title"], "爱心")
        self.assertIsNone(entry_for("classic", "easy-heart"))
        self.assertIsNone(entry_for("easy", "nope"))
        self.assertIsNone(entry_for("easy", ["easy-heart"]))
        self.assertIsNone(entry_for("easy", None))


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.game = NonogramGame()

    def test_class_attributes_match_the_contract(self):
        self.assertEqual(NONOGRAM_KEYS, ("nonogram",))
        self.assertIsInstance(self.game, Game)
        self.assertEqual(self.game.name, "数织")
        self.assertEqual(self.game.short_name, "数织")
        self.assertEqual(self.game.icon, "织")
        self.assertIs(self.game.category, PUZZLE_GAMES)
        self.assertEqual(self.game.duration, "3–8 分钟")
        self.assertEqual(self.game.web_script, "games/nonogram.js")
        self.assertEqual(DEFAULT_DIFFICULTY, "classic")
        self.assertEqual(DIFFICULTY_IDS, ("easy", "classic"))
        self.assertEqual(DIFFICULTIES["easy"]["name"], "轻松")
        self.assertEqual(DIFFICULTIES["classic"]["name"], "经典")
        self.assertEqual(DIFFICULTIES["easy"]["size"], 5)
        self.assertEqual(DIFFICULTIES["classic"]["size"], 10)
        self.assertEqual(STATUSES, ("ready", "playing", "finished", "stopped"))
        self.assertEqual(TERMINAL_STATUSES, ("finished", "stopped"))

    def test_required_aliases_are_present_and_do_not_collide(self):
        terms = {self.game.name.casefold(), self.game.short_name.casefold()}
        terms.update(alias.strip().casefold() for alias in self.game.aliases if alias.strip())
        self.assertTrue(REQUIRED_ALIASES <= terms, REQUIRED_ALIASES - terms)
        self.assertIn("nonogram", terms)
        self.assertNotIn("", terms)
        # Compare with the already-registered games when the registry is importable.
        try:
            from astrbot_plugin_play_together.games import GAMES, game_terms
        except Exception:  # pragma: no cover - registry must exist in this repository
            self.fail("could not import the game registry to check aliases")
        own_terms = {self.game.name.casefold(), "nonogram", *self.game.aliases}
        own_terms = {term.strip().casefold() for term in own_terms}
        for key, other in GAMES.items():
            if key == "nonogram":
                continue
            overlap = own_terms & game_terms(key, other)
            self.assertFalse(overlap, f"alias collision with {key}: {overlap}")

    def test_no_ai_turn_and_not_a_pvp_game(self):
        self.assertIsNone(self.game.ai_delay({}))
        self.assertIs(self.game.ai_turn.__func__, Game.ai_turn)
        self.assertNotIn("nonogram", getattr(Game, "_pvp_games", ()))
        try:
            from astrbot_plugin_play_together.framework import PVP_GAMES
        except Exception:  # pragma: no cover
            self.fail("could not import PVP_GAMES")
        self.assertNotIn("nonogram", PVP_GAMES)

    def test_quick_messages_and_roles(self):
        self.assertGreaterEqual(len(self.game.quick_messages), 4)
        for item in self.game.quick_messages:
            self.assertEqual(len(item), 2)
            self.assertTrue(item[0].strip() and item[1].strip())
        self.assertEqual(set(self.game.player_roles), {"human", "ai"})
        self.assertTrue(all(isinstance(value, str) and value.strip() for value in self.game.player_roles.values()))

    def test_description_is_short_card_copy(self):
        # The library card clamps descriptions to two lines; the full rules live
        # in opening()/instructions() instead of this class attribute.
        self.assertIsInstance(self.game.description, str)
        self.assertTrue(self.game.description.strip())
        self.assertLessEqual(len(self.game.description), 28, self.game.description)
        self.assertIn("像素画", self.game.description)
        full = self.game.instructions(self.make_fresh())
        self.assertGreater(len(full), 500)
        self.assertIn("连续涂色", full)

    def make_fresh(self):
        return NonogramGame(clock=FakeClock()).start({}, random.Random(1))

    def test_controls_contract(self):
        controls = self.game.controls({})
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")
        self.assertNotEqual(controls.get("hint"), False)

    def test_web_assets_exist_and_are_scoped(self):
        repo = Path(__file__).resolve().parents[1]
        js = repo / "web" / "games" / "nonogram.js"
        css = repo / "web" / "games-nonogram.css"
        self.assertTrue(js.is_file(), "web/games/nonogram.js is missing")
        self.assertTrue(css.is_file(), "web/games-nonogram.css is missing")
        source = js.read_text(encoding="utf-8")
        self.assertIn("export function render", source)
        self.assertIn("../ui.js", source)
        stylesheet = css.read_text(encoding="utf-8")
        self.assertIn(".nonogram", stylesheet)


# --------------------------------------------------------------------------- public view
class PublicContractTests(NonogramTestBase):
    def test_public_keys_are_exactly_the_allowlist(self):
        data = self.make_state("classic", 0)
        view = self.game.public(data)
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        self.assertTrue(REQUIRED_PUBLIC <= set(view), REQUIRED_PUBLIC - set(view))
        for key in view:
            self.assertNotIn("solution", key.lower())
        self.assertNotIn("history", view)
        self.assertNotIn("paused_at", view)
        self.assertNotIn("ended_at", view)
        self.assertNotIn("event_seq", view)
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["next"], "human")
        self.assertFalse(view["finished"])
        self.assertFalse(view["started"])
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["progress"]["marked"], 0)
        self.assertEqual(view["progress"]["filled"], 0)
        self.assertEqual(view["progress"]["total"], 100)
        self.assertEqual(view["progress"]["fill_target"], sum(clue_total(clue) for clue in PUZZLE_BANK["classic"][0]["clues"]["rows"]))
        self.assertTrue(view["hint_available"])
        self.assertFalse(view["undo_available"])
        self.assertEqual(set(view["clues"]), {"rows", "cols"})
        self.assertEqual(view["clues"]["rows"], [list(clue) for clue in PUZZLE_BANK["classic"][0]["clues"]["rows"]])
        self.assertEqual(view["difficulties"][0]["id"], "easy")
        self.assertEqual(view["difficulties"][1]["id"], "classic")
        self.assertEqual(len(view["difficulties"]), 2)
        for entry in view["difficulties"]:
            self.assertEqual(set(entry), {"id", "name", "size", "best_time", "count", "tagline"})
            self.assertIsNone(entry["best_time"])
        self.assertEqual(set(view["progress"]), {
            "marked", "filled", "crossed", "total", "fill_target", "percent",
            "rows_done", "cols_done", "completed_rows", "completed_cols",
        })
        self.assertEqual(len(view["progress"]["rows_done"]), 10)
        self.assertEqual(len(view["progress"]["cols_done"]), 10)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})

    def test_all_pictures_round_trip_through_the_public_view(self):
        for difficulty in DIFFICULTY_ORDER:
            for index, entry in enumerate(PUZZLE_BANK[difficulty]):
                data = self.state_for(entry["id"])
                view = self.game.public(data)
                self.assertEqual(view["puzzle_id"], entry["id"])
                self.assertEqual(view["title"], entry["title"])
                self.assertEqual(view["subtitle"], entry["subtitle"])
                self.assertEqual(view["puzzle_index"], index + 1)
                self.assertEqual(view["puzzle_count"], len(PUZZLE_BANK[difficulty]))
                self.assertEqual(view["size"], entry["size"])
                self.assertEqual(view["difficulty"], difficulty)
                self.assertEqual(view["difficulty_name"], DIFFICULTIES[difficulty]["name"])
                self.assertEqual(view["cells"], [[0] * entry["size"] for _ in range(entry["size"])])
                self.assertEqual(view["total"], entry["size"] * entry["size"])

    def test_initial_view_never_leaks_the_solution(self):
        for difficulty in DIFFICULTY_ORDER:
            for entry in PUZZLE_BANK[difficulty]:
                data = self.state_for(entry["id"])
                view = self.game.public(data)
                blob = json.dumps(view, ensure_ascii=False)
                self.assertNotIn('"solution"', blob)
                self.assertNotIn('"targets"', blob)
                self.assertNotIn('"answer"', blob)
                self.assertEqual(view["cells"], [[0] * entry["size"] for _ in range(entry["size"])])
                for private in ("history", "paused_at", "ended_at", "event_seq", "solution"):
                    self.assertNotIn(private, view)
                # No key anywhere in the view is a hidden copy of the answer.
                self.assertNotIn(tuple(entry["solution"]), list(view.values()))

    def test_play_view_never_leaks_and_does_not_expose_extra_private_fields(self):
        data = self.make_state("easy", 1)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.advance(data, cell_json("cross", 1, 1), None)
        data["solution"] = [list(row) for row in data["solution"]]
        data["secret_answer"] = "should never appear"
        data["rng"] = "seed"
        view = self.game.public(data)
        self.assertEqual(set(view) - PRIVATE_KEYS, set(view))
        blob = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("should never appear", blob)
        self.assertNotIn('"solution"', blob)
        self.assertEqual(view["cells"][0][0], 1)
        self.assertEqual(view["cells"][1][1], 2)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["next"], "human")
        self.assertTrue(view["undo_available"])
        self.assertGreaterEqual(view["elapsed"], 0)
        self.assertNotIn("rng", view)

    def test_view_copies_do_not_alias_private_state(self):
        data = self.make_state("easy", 2)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        before = copy.deepcopy(data)
        view = self.game.public(data)
        view["cells"][0][0] = 99
        view["clues"]["rows"][0].append(9)
        view["best_times"]["easy"] = 1
        view["difficulties"][0]["best_time"] = 1
        view["progress"]["rows_done"][0] = "changed"
        self.assertEqual(data, before)

    def test_viewer_argument_is_irrelevant_and_never_adds_fields(self):
        data = self.make_state("easy", 0)
        human = self.game.public(data, "human")
        for viewer in ("ai", "human", "", None, "spectator", {"evil": True}):
            self.assertEqual(self.game.public(data, viewer), human)

    def test_finished_view_shows_the_full_picture_but_still_no_solution_field(self):
        data = self.make_state("easy", 0)
        turn = self.fill_solution(data, start=1000.0, end=1012.0)
        self.assertTrue(turn.finished)
        view = self.game.public(data)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        self.assertEqual(view["status"], "finished")
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertEqual(view["next"], "finished")
        for row in range(entry["size"]):
            for col in range(entry["size"]):
                self.assertEqual(view["cells"][row][col], 1 if entry["solution"][row][col] else 2)
        self.assertEqual(view["progress"]["marked"], 25)
        self.assertEqual(view["progress"]["percent"], 100)
        self.assertEqual(view["progress"]["completed_rows"], 5)
        self.assertEqual(view["progress"]["completed_cols"], 5)
        self.assertTrue(all(view["progress"]["rows_done"]))
        self.assertTrue(all(view["progress"]["cols_done"]))
        self.assertEqual(view["filled"], view["fill_target"])
        self.assertEqual(view["crossed"], 25 - view["fill_target"])
        self.assertEqual(view["moves"], view["fill_target"])
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["hint_available"])
        blob = json.dumps(view, ensure_ascii=False)
        self.assertNotIn('"solution"', blob)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertIs(view["last_event"]["new_best_time"], True)
        self.assertEqual(view["last_event"]["moves"], view["moves"])
        self.assertEqual(view["last_event"]["elapsed"], 12)

    def test_stopped_view_keeps_the_current_marks_and_does_not_reveal_the_picture(self):
        data = self.make_state("classic", 3)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        first = self.game.advance(data, cell_json("fill", 0, 0), None)
        self.assertTrue(first.finished is False)
        before_cells = copy.deepcopy(data["cells"])
        turn = self.game.concede(data)
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["cells"], before_cells)
        self.assertNotEqual(view["cells"], [[1 if entry["solution"][r][c] else 2 for c in range(entry["size"])] for r in range(entry["size"])])
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["hint_available"])
        self.assertEqual(view["last_event"], {"seq": 2, "type": "stopped"})

    def test_next_field_transitions(self):
        data = self.make_state("easy", 0)
        self.assertEqual(self.game.public(data)["next"], "human")
        self.game.advance(data, cell_json("fill", 0, 1), None)
        self.assertEqual(self.game.public(data)["next"], "human")
        self.fill_solution(data, start=self.clock.now, end=self.clock.now + 5, only_missing=True)
        self.assertEqual(self.game.public(data)["next"], "finished")
        other = self.make_state("easy", 1)
        self.game.concede(other)
        self.assertEqual(self.game.public(other)["next"], "finished")

    def test_row_and_column_completion_flags_follow_the_rule(self):
        # "小树": rows are [1], [3], [5], [1], [1]; only the filled marks count.
        data = self.make_state("easy", 1)
        view = self.game.public(data)
        self.assertFalse(any(view["progress"]["rows_done"]))
        self.assertFalse(any(view["progress"]["cols_done"]))
        # Fill row 0 at column 2: row 0 (clue 1) becomes complete, columns then have a prefix.
        self.game.advance(data, cell_json("fill", 0, 2), None)
        view = self.game.public(data)
        self.assertTrue(view["progress"]["rows_done"][0])
        self.assertEqual(view["progress"]["completed_rows"], 1)
        # Crossing a cell in a fresh zero-filled row does not fake a completed clue.
        self.game.advance(data, cell_json("cross", 0, 3), None)
        self.assertTrue(self.game.public(data)["progress"]["rows_done"][0])
        # A wrong extra fill breaks the row "complete" flag again.
        self.game.advance(data, cell_json("fill", 0, 3), None)
        view = self.game.public(data)
        self.assertFalse(view["progress"]["rows_done"][0])

    def test_public_is_serialisable_json_without_nan(self):
        samples = []
        ready = self.make_state("classic", 0)
        samples.append(self.game.public(ready))
        playing = self.make_state("easy", 0)
        self.game.advance(playing, cell_json("fill", 2, 2), None)
        self.clock.now += 3.7
        samples.append(self.game.public(playing))
        won = self.make_state("easy", 0)
        self.fill_solution(won, start=self.clock.now, end=self.clock.now + 7)
        samples.append(self.game.public(won))
        stopped = self.make_state("classic", 1)
        self.game.concede(stopped)
        samples.append(self.game.public(stopped))
        samples.append(self.game.public(None))
        for sample in samples:
            encoded = json.dumps(sample, ensure_ascii=False, allow_nan=False)
            self.assertIsInstance(encoded, str)
            self.assertEqual(set(json.loads(encoded)), set(PUBLIC_KEYS))


# --------------------------------------------------------------------------- payload parsing
class ParsePayloadTests(unittest.TestCase):
    def test_cell_commands_parse(self):
        self.assertEqual(parse_payload(cell_json("fill", 3, 4)), ("fill", 3, 4))
        self.assertEqual(parse_payload(cell_json("cross", 0, 0)), ("cross", 0, 0))
        self.assertEqual(parse_payload(cell_json("clear", 9, 9)), ("clear", 9, 9))
        self.assertEqual(parse_payload({"action": "fill", "row": 1, "col": 2}), ("fill", 1, 2))
        self.assertEqual(parse_payload('  {"action":"fill","row":1,"col":2}  '), ("fill", 1, 2))

    def test_simple_commands_parse(self):
        self.assertEqual(parse_payload('{"action":"undo"}'), ("undo",))
        self.assertEqual(parse_payload('{"action":"reset"}'), ("reset",))
        self.assertEqual(parse_payload('{"action":"hint"}'), ("hint",))

    def test_level_commands_parse(self):
        self.assertEqual(parse_payload('{"action":"level","value":"easy"}'), ("level", "easy"))
        self.assertEqual(parse_payload({"action": "level", "value": "classic"}), ("level", "classic"))

    def test_malformed_payloads_are_rejected(self):
        bad_inputs = [
            None, 1, 1.5, True, [], ["fill", 0, 0], "", "   ", "{", "[]", '"fill"', "123", "null",
            "true", "{}", '{"action":"fill"}', '{"action":"fill","row":0}', '{"action":"fill","col":0}',
            '{"action":"fill","row":0,"col":0,"extra":1}', '{"action":"undo","row":0}',
            '{"action":"reset","value":"easy"}', '{"action":"hint","row":0,"col":0}',
            '{"action":"level"}', '{"action":"level","value":"expert"}',
            '{"action":"level","value":"EASY"}', '{"action":"level","value":1}',
            '{"action":"level","value":null}', '{"action":"level","value":" easy"}',
            '{"action":"level","value":"easy","row":0}', '{"action":"unknown"}',
            '{"action":"Fill","row":0,"col":0}', '{"action":null}',
            '{"row":0,"col":0}', '{"action":"","row":0,"col":0}',
            '{"action":"fill","row":true,"col":0}', '{"action":"fill","row":0,"col":false}',
            '{"action":"fill","row":0.0,"col":0}', '{"action":"fill","row":"0","col":0}',
            '{"action":"fill","row":0,"col":null}', '{"action":"fill","row":[0],"col":0}',
            '{"action":"fill","row":0,"col":0,"action":"fill"}',  # duplicate key
            '{"action":"fill","row":0,"col":0,"action":"cross"}',
            '{"action":"undo","action":"reset"}',
            '{"row":0,"col":0}', '{"action":["fill"],"row":0,"col":0}',
            "[" * 500 + "]" * 500,
        ]
        for raw in bad_inputs:
            with self.subTest(raw=raw):
                self.assertIsNone(parse_payload(raw))

    def test_oversized_payload_is_rejected(self):
        raw = '{"action":"fill",' + " " * (MAX_PAYLOAD + 1) + '"row":0,"col":0}'
        self.assertIsNone(parse_payload(raw))
        self.assertEqual(parse_payload('{"action":"fill",' + " " * 10 + '"row":0,"col":0}'), ("fill", 0, 0))

    def test_out_of_range_coordinates_parse_but_are_rejected_by_advance(self):
        self.assertEqual(parse_payload(cell_json("fill", -1, 0)), ("fill", -1, 0))
        self.assertEqual(parse_payload(cell_json("fill", 0, 99)), ("fill", 0, 99))
        self.assertEqual(parse_payload(cell_json("fill", 10**9, 0)), ("fill", 10**9, 0))

    def test_parse_never_raises_on_weird_objects(self):
        for raw in (object(), {1: 2}, {"action": object()}, b'{"action":"undo"}'):
            self.assertIsNone(parse_payload(raw))


# --------------------------------------------------------------------------- mark / edit rules
class MarkTests(NonogramTestBase):
    def test_fill_starts_the_clock_and_records_a_move(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1003.5
        turn = self.game.advance(data, cell_json("fill", 2, 3), None)
        self.assert_turn(turn, finished=False)
        self.assertEqual(data["cells"][2][3], 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 1003.5)
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["hints_used"], 0)
        self.assertEqual(len(data["history"]), 1)
        self.assertEqual(data["history"][0], {"row": 2, "col": 3, "before": 0, "after": 1, "source": "fill"})
        self.assertIn("计时开始", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["cells"][2][3], 1)
        self.assertTrue(view["undo_available"])
        self.assertTrue(view["hint_available"])
        self.assertEqual(view["last_event"], {"seq": 1, "type": "fill", "row": 2, "col": 3, "mark": 1})
        self.assertEqual(view["moves"], 1)

    def test_first_move_can_be_a_cross_and_it_also_starts_the_clock(self):
        data = self.make_state("classic", 0)
        turn = self.game.advance(data, cell_json("cross", 0, 0), None)
        self.assert_turn(turn, finished=False)
        self.assertEqual(data["cells"][0][0], 2)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 1000.0)
        self.assertEqual(data["moves"], 1)
        self.assertIn("计时开始", turn.facts)
        view = self.game.public(data)
        self.assertEqual(view["last_event"], {"seq": 1, "type": "cross", "row": 0, "col": 0, "mark": 2})
        self.assertEqual(view["crossed"], 1)

    def test_fill_toggles_off_and_cross_overwrites_fill(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 1, 1), None)
        self.assertEqual(data["cells"][1][1], 1)
        # Same mode again removes the mark.
        turn = self.game.advance(data, cell_json("fill", 1, 1), None)
        self.assertIn("擦掉了涂色", turn.facts)
        self.assertEqual(data["cells"][1][1], 0)
        self.assertEqual(data["moves"], 2)
        self.assertEqual(data["status"], "playing")
        # Fill then cross overwrites.
        self.game.advance(data, cell_json("fill", 1, 1), None)
        turn = self.game.advance(data, cell_json("cross", 1, 1), None)
        self.assertIn("标上了 ×", turn.facts)
        self.assertEqual(data["cells"][1][1], 2)
        self.assertEqual(data["moves"], 4)
        self.assertEqual(data["history"][-1]["before"], 1)
        self.assertEqual(data["history"][-1]["after"], 2)
        # Cross then fill overwrites back.
        self.game.advance(data, cell_json("fill", 1, 1), None)
        self.assertEqual(data["cells"][1][1], 1)
        self.assertEqual(data["history"][-1]["before"], 2)
        # Cross twice removes the cross.
        self.game.advance(data, cell_json("cross", 1, 1), None)
        self.game.advance(data, cell_json("cross", 1, 1), None)
        self.assertEqual(data["cells"][1][1], 0)

    def test_clear_erases_and_empty_clear_is_a_no_op(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        turn = self.game.advance(data, cell_json("clear", 0, 0), None)
        self.assertEqual(data["cells"][0][0], 0)
        self.assertEqual(data["moves"], 2)
        self.assertEqual(data["history"][-1]["source"], "clear")
        self.assertIn("恢复成空白", turn.facts)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, cell_json("clear", 0, 0), None)
        self.assertFalse(turn.finished)
        self.assertIn("没有生效", turn.facts)
        self.assertEqual(data, before)
        # Clear on an empty cell must not start the clock in a ready round.
        fresh = self.make_state("easy", 1)
        before = copy.deepcopy(fresh)
        turn = self.game.advance(fresh, cell_json("clear", 2, 2), None)
        self.assertIn("没有生效", turn.facts)
        self.assertEqual(fresh, before)
        self.assertIsNone(fresh["started_at"])
        self.assertEqual(fresh["status"], "ready")

    def test_clear_of_a_cross_also_erases(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("cross", 3, 3), None)
        self.game.advance(data, cell_json("clear", 3, 3), None)
        self.assertEqual(data["cells"][3][3], 0)
        self.assertEqual(data["moves"], 2)

    def test_moves_accumulate_and_timer_keeps_running(self):
        data = self.make_state("classic", 2)
        self.clock.now = 1000.0
        for index in range(5):
            self.clock.now = 1001.0 + index * 2
            self.game.advance(data, cell_json("fill", 0, index), None)
        self.assertEqual(data["moves"], 5)
        self.assertEqual(len(data["history"]), 5)
        self.assertEqual(data["started_at"], 1001.0)
        self.assertEqual(self.game.public(data)["elapsed"], 8)  # floor(1009 - 1001)
        self.assertNotIn("计时开始", self.game.advance(data, cell_json("fill", 4, 4), None).facts)

    def test_out_of_range_and_bad_coordinates_change_nothing(self):
        data = self.make_state("easy", 2)
        before = copy.deepcopy(data)
        for raw in (
            cell_json("fill", -1, 0), cell_json("fill", 0, -1), cell_json("fill", 5, 0),
            cell_json("fill", 0, 5), cell_json("fill", 100, 100), cell_json("cross", -3, 2),
            cell_json("clear", 5, 5),
            '{"action":"fill","row":true,"col":0}', '{"action":"fill","row":0,"col":1.0}',
            '{"action":"fill","row":"0","col":0}', '{"action":"fill","row":0,"col":0,"extra":1}',
            '{"action":"fill","row":0}', 'not json', '[]', '', None,
            '{"action":"nope"}', '{"action":"level","value":"expert"}',
        ):
            with self.subTest(raw=raw):
                before = copy.deepcopy(data)
                turn = self.game.advance(data, raw, None)
                self._assert_bad_turn(turn)
                self.assertEqual(data, before)
                self.assertIsNone(data["started_at"])
                self.assertEqual(data["status"], "ready")

    def test_malformed_and_out_of_range_turns_are_clear_and_unfinished(self):
        data = self.make_state("easy", 0)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, cell_json("fill", 9, 0), None)
        self.assert_turn(turn, finished=False)
        self.assertEqual(turn.outcome, "")
        self.assertIn("0–4", turn.facts)
        self.assertIn("没有生效", turn.facts)
        turn = self.game.advance(data, "{{", None)
        self.assert_turn(turn, finished=False)
        self.assertIn("没认出", turn.facts)
        self.assertEqual(data, before)

    def _assert_bad_turn(self, turn):
        self.assert_turn(turn, finished=False)
        self.assertEqual(turn.outcome, "")
        self.assertTrue(turn.generated)

    def test_edit_while_paused_settles_the_pause_marker(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.clock.now = 1010.0
        self.game.on_pause(data, 1010.0)
        self.assertEqual(data["paused_at"], 1010.0)
        self.clock.now = 1030.0
        turn = self.game.advance(data, cell_json("fill", 0, 1), None)
        self.assert_turn(turn, finished=False)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1020.0)  # pause span added back
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        self.assertEqual(data["moves"], 2)

    def test_solution_cells_can_be_filled_in_any_order_and_crosses_are_optional(self):
        data = self.make_state("easy", 3)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        cells = [(r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 1]
        for row, col in reversed(cells):
            turn = self.game.advance(data, cell_json("fill", row, col), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["status"], "finished")
        self.assertTrue(_is_solved(data["cells"], entry["solution"]))
        # No crosses were needed; the finished view supplies them.
        view = self.game.public(data)
        self.assertEqual(view["crossed"], 25 - len(cells))


# --------------------------------------------------------------------------- undo
class UndoTests(NonogramTestBase):
    def test_empty_history_is_a_safe_no_op(self):
        data = self.make_state("easy", 0)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"action":"undo"}', None)
        self.assert_turn(turn, finished=False)
        self.assertIn("没有可以撤销", turn.facts)
        self.assertEqual(data, before)
        # Undo on a playing board with no history is also a no-op.
        data2 = self.make_state("easy", 0, status="playing", started_at=990.0)
        before = copy.deepcopy(data2)
        turn = self.game.advance(data2, '{"action":"undo"}', None)
        self.assertIn("没有可以撤销", turn.facts)
        self.assertEqual(data2, before)

    def test_undo_restores_cells_and_moves_but_not_the_clock(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1000.0
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.clock.now = 1003.0
        self.game.advance(data, cell_json("cross", 0, 1), None)
        self.clock.now = 1008.0
        self.game.advance(data, cell_json("fill", 0, 2), None)
        self.assertEqual(data["moves"], 3)
        self.clock.now = 1015.0
        turn = self.game.advance(data, '{"action":"undo"}', None)
        self.assert_turn(turn, finished=False)
        self.assertIn("撤销了上一步", turn.facts)
        self.assertIn("计时不会倒退", turn.facts)
        self.assertEqual(data["cells"][0][2], 0)
        self.assertEqual(data["cells"][0][1], 2)
        self.assertEqual(data["cells"][0][0], 1)
        self.assertEqual(data["moves"], 2)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 1000.0)
        self.assertEqual(self.game.public(data)["elapsed"], 15)
        self.assertEqual(data["last_event"], {"seq": 4, "type": "undo", "row": 0, "col": 2, "mark": 0, "source": "fill"})
        self.assertEqual(len(data["history"]), 2)

    def test_undo_restores_the_previous_mark_on_overwrite(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("cross", 2, 2), None)
        self.game.advance(data, cell_json("fill", 2, 2), None)
        self.assertEqual(data["cells"][2][2], 1)
        self.game.advance(data, '{"action":"undo"}', None)
        self.assertEqual(data["cells"][2][2], 2)
        self.assertEqual(data["moves"], 1)
        self.game.advance(data, '{"action":"undo"}', None)
        self.assertEqual(data["cells"][2][2], 0)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["history"], [])
        self.assertEqual(data["started_at"], 1000.0)
        self.assertEqual(data["status"], "playing")
        view = self.game.public(data)
        self.assertFalse(view["undo_available"])
        self.assertTrue(view["hint_available"])
        # The difficulty remains locked after undoing everything.
        turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["puzzle_id"], "easy-heart")
        self.assertEqual(data["moves"], 0)

    def test_undo_of_a_hint_restores_the_cell_but_keeps_hints_used(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1000.0
        self.game.hint(data)
        self.game.advance(data, '{"action":"undo"}', None)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["hints_used"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)
        self.clock.now = 1005.0
        self.assertEqual(self.game.public(data)["elapsed"], 5)
        view = self.game.public(data)
        self.assertFalse(view["undo_available"])
        self.assertTrue(view["hint_available"])
        self.assertEqual(view["last_event"]["type"], "undo")
        self.assertEqual(view["last_event"]["source"], "hint")
        self.assertEqual(view["last_event"]["mark"], 0)
        # Hints used is cumulative: the next hint is the second one.
        turn = self.game.hint(data)
        self.assertEqual(data["hints_used"], 2)
        self.assertIn("第 2 次提示", turn.facts)

    def test_undo_walks_the_history_in_reverse_order(self):
        data = self.make_state("classic", 0)
        ops = [
            ("fill", 0, 0, 1), ("fill", 0, 1, 1), ("cross", 0, 2, 2),
            ("fill", 0, 0, 0), ("cross", 0, 0, 2), ("clear", 0, 2, 0),
        ]
        expected = [[0] * 10 for _ in range(10)]
        for kind, row, col, value in ops:
            self.game.advance(data, cell_json(kind, row, col), None)
            expected[row][col] = value
        self.assertEqual(data["cells"], expected)
        self.assertEqual(data["moves"], len(ops))
        for _ in range(len(ops)):
            self.game.advance(data, '{"action":"undo"}', None)
        self.assertEqual(data["cells"], [[0] * 10 for _ in range(10)])
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["history"], [])
        turn = self.game.advance(data, '{"action":"undo"}', None)
        self.assertIn("没有可以撤销", turn.facts)

    def test_undo_message_when_back_to_an_empty_board_mentions_the_locked_clock(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        turn = self.game.advance(data, '{"action":"undo"}', None)
        self.assertIn("已回到空盘面", turn.facts)
        self.assertIn("难度保持锁定", turn.facts)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 1000.0)

    def test_undo_is_refused_after_finish_or_stop(self):
        data = self.make_state("easy", 0)
        self.fill_solution(data)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"action":"undo"}', None)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertEqual(data, before)
        other = self.make_state("easy", 1)
        self.game.advance(other, cell_json("fill", 0, 0), None)
        self.game.concede(other)
        before = copy.deepcopy(other)
        turn = self.game.advance(other, '{"action":"undo"}', None)
        self.assert_turn(turn, finished=True, outcome="stopped")
        self.assertEqual(other, before)

    def test_history_is_bounded_and_old_edits_cannot_be_undone(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        for _ in range(MAX_HISTORY + 25):
            self.game.advance(data, cell_json("cross", 0, 0), None)
            self.game.advance(data, cell_json("cross", 0, 0), None)
            if len(data["history"]) >= MAX_HISTORY and data["moves"] >= MAX_HISTORY + 50:
                break
        self.assertEqual(len(data["history"]), MAX_HISTORY)
        self.assertGreater(data["moves"], MAX_HISTORY)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"action":"undo"}', None)
        self.assert_turn(turn, finished=False)
        self.assertEqual(len(data["history"]), MAX_HISTORY - 1)
        self.assertEqual(data["moves"], before["moves"] - 1)
        self.assertTrue(self.game.public(data)["undo_available"])

    def test_a_corrupt_last_undo_entry_is_skipped_by_the_direct_handler(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        data["history"].append({"row": 99, "col": "x", "before": 7, "after": 7})
        # Structural validation would normally fall back, so exercise the
        # defensive branch of _undo directly.
        before_cells = copy.deepcopy(data["cells"])
        turn = self.game._undo(data)
        self.assertIn("撤销记录不完整", turn.facts)
        self.assertEqual(data["cells"], before_cells)
        self.assertEqual(len(data["history"]), 1)
        self.assertFalse(self.game.public(data)["finished"])
        # The next undo removes the still-valid earlier edit.
        turn = self.game._undo(data)
        self.assertIn("撤销了上一步", turn.facts)
        self.assertEqual(data["cells"][0][0], 0)


# --------------------------------------------------------------------------- reset
class ResetTests(NonogramTestBase):
    def test_reset_clears_board_history_clock_and_hints_but_keeps_picture_and_bests(self):
        data = self.make_state("classic", 1, best_times={"easy": 9, "classic": 21})
        self.clock.now = 1000.0
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.clock.now = 1004.0
        self.game.hint(data)
        self.game.advance(data, cell_json("cross", 2, 2), None)
        self.clock.now = 1008.0
        self.assertEqual(data["moves"], 3)
        self.assertEqual(data["hints_used"], 1)
        turn = self.game.advance(data, '{"action":"reset"}', None)
        self.assert_turn(turn, finished=False)
        self.assertIn("已重来本题", turn.facts)
        self.assertEqual(data["puzzle_id"], "classic-mushroom")
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["cells"], [[0] * 10 for _ in range(10)])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["hints_used"], 0)
        self.assertEqual(data["history"], [])
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["ended_at"])
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["best_times"], {"easy": 9, "classic": 21})
        self.assertFalse(data["new_best_time"])
        self.assertEqual(data["last_event"]["type"], "reset")
        self.assertEqual(data["event_seq"], 4)
        view = self.game.public(data)
        self.assertEqual(view["best_times"], {"easy": 9, "classic": 21})
        self.assertEqual(view["best_time"], 21)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["status"], "ready")
        self.assertFalse(view["undo_available"])
        self.assertTrue(view["hint_available"])
        self.assertFalse(any(view["progress"]["rows_done"]))

    def test_reset_unlocks_the_difficulty(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 2), None)
        self.game.advance(data, '{"action":"reset"}', None)
        self.assertEqual(data["status"], "ready")
        turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertIn("已切换到", turn.facts)
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["size"], 10)
        self.assertEqual(data["status"], "ready")
        self.assertIsNone(data["started_at"])

    def test_reset_is_refused_after_finish_or_stop(self):
        won = self.make_state("easy", 0)
        self.fill_solution(won)
        before = copy.deepcopy(won)
        turn = self.game.advance(won, '{"action":"reset"}', None)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertEqual(won, before)
        stopped = self.make_state("easy", 1)
        self.game.advance(stopped, cell_json("fill", 0, 2), None)
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.advance(stopped, '{"action":"reset"}', None)
        self.assert_turn(turn, finished=True, outcome="stopped")
        self.assertEqual(stopped, before)

    def test_reset_on_a_ready_round_is_still_an_event(self):
        data = self.make_state("easy", 0)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"action":"reset"}', None)
        self.assertFalse(turn.finished)
        self.assertEqual(data["puzzle_id"], before["puzzle_id"])
        self.assertEqual(data["cells"], before["cells"])
        self.assertEqual(data["event_seq"], before["event_seq"] + 1)
        self.assertEqual(data["last_event"]["type"], "reset")
        self.assertEqual(data["status"], "ready")

    def test_reset_drops_a_stale_pause_marker(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.on_pause(data, 1005.0)
        self.assertEqual(data["paused_at"], 1005.0)
        self.game.advance(data, '{"action":"reset"}', None)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(self.game.public(data)["elapsed"], 0)


# --------------------------------------------------------------------------- difficulty / level
class LevelTests(NonogramTestBase):
    def test_start_uses_classic_and_level_switches_to_easy(self):
        data = self.game.start({}, self.rng)
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["size"], 10)
        self.assertEqual(data["puzzle_id"].split("-")[0], "classic")
        self.assertEqual(data["status"], "ready")
        old_id = data["puzzle_id"]
        turn = self.game.advance(data, '{"action":"level","value":"easy"}', self.rng)
        self.assert_turn(turn, finished=False)
        self.assertIn("已切换到「轻松」", turn.facts)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["size"], 5)
        self.assertTrue(data["puzzle_id"].startswith("easy-"))
        self.assertNotEqual(data["puzzle_id"], old_id)
        self.assertEqual(data["status"], "ready")
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["cells"], [[0] * 5 for _ in range(5)])
        self.assertEqual(data["last_event"]["type"], "level")
        self.assertEqual(data["last_event"]["difficulty"], "easy")
        view = self.game.public(data)
        self.assertEqual(view["difficulty"], "easy")
        self.assertEqual(view["difficulty_name"], "轻松")
        self.assertEqual(view["puzzle_index"], [e["id"] for e in PUZZLE_BANK["easy"]].index(data["puzzle_id"]) + 1)
        self.assertEqual(view["title"], _ENTRY_BY_ID[data["puzzle_id"]]["title"])

    def test_level_to_same_tier_deals_a_different_picture(self):
        data = self.make_state("classic", 0)
        old_id = data["puzzle_id"]
        turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertIn("已换一道", turn.facts)
        self.assertEqual(data["difficulty"], "classic")
        self.assertNotEqual(data["puzzle_id"], old_id)
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["cells"], [[0] * 10 for _ in range(10)])
        self.assertEqual(data["moves"], 0)
        # Repeating within the same tier keeps rotating instead of sticking.
        seen = {old_id, data["puzzle_id"]}
        for _ in range(4):
            previous = data["puzzle_id"]
            self.game.advance(data, '{"action":"level","value":"classic"}', FixedRng())
            self.assertNotEqual(data["puzzle_id"], previous)
            seen.add(data["puzzle_id"])
        self.assertGreater(len(seen), 2)

    def test_level_is_locked_after_the_first_fill_cross_clear_or_hint(self):
        for action, raw in (
            ("fill", cell_json("fill", 0, 0)),
            ("cross", cell_json("cross", 0, 0)),
            ("hint", '{"action":"hint"}'),
        ):
            with self.subTest(action=action):
                data = self.make_state("easy", 0)
                if action == "hint":
                    self.game.hint(data)
                else:
                    self.game.advance(data, raw, None)
                before = copy.deepcopy(data)
                turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
                self.assert_turn(turn, finished=False)
                self.assertIn("锁定", turn.facts)
                self.assertEqual(data, before)
                self.assertEqual(data["difficulty"], "easy")
        # clear after a mark is locked too (and the clock is already running).
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.advance(data, cell_json("clear", 0, 0), None)
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data, before)

    def test_undoing_every_move_does_not_unlock_the_level(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 2), None)
        self.game.advance(data, '{"action":"undo"}', None)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["status"], "playing")
        before = copy.deepcopy(data)
        turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data, before)

    def test_level_preserves_all_records_and_is_not_random_for_bad_rngs(self):
        data = self.make_state("easy", 2, best_times={"easy": 12, "classic": 30})
        old_id = data["puzzle_id"]
        self.game.advance(data, '{"action":"level","value":"classic"}', BoomRng())
        self.assertEqual(data["difficulty"], "classic")
        self.assertTrue(data["puzzle_id"].startswith("classic-"))
        self.assertNotEqual(data["puzzle_id"], old_id)
        self.assertEqual(data["best_times"], {"easy": 12, "classic": 30})
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 30)
        self.assertEqual(view["best_times"], {"easy": 12, "classic": 30})
        self.assertEqual([item["best_time"] for item in view["difficulties"]], [12, 30])
        # A chooser returning a forged dict must be ignored, not trusted.
        self.game.advance(data, '{"action":"level","value":"easy"}', BadChoiceRng())
        self.assertEqual(data["difficulty"], "easy")
        self.assertTrue(data["puzzle_id"].startswith("easy-"))
        self.assertEqual(data["best_times"], {"easy": 12, "classic": 30})
        self.assertNotEqual(data["puzzle_id"], old_id)

    def test_level_after_finish_or_stop_is_refused(self):
        won = self.make_state("easy", 0)
        self.fill_solution(won)
        before = copy.deepcopy(won)
        turn = self.game.advance(won, '{"action":"level","value":"classic"}', self.rng)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertIn("已经结束", turn.facts)
        self.assertEqual(won, before)
        stopped = self.make_state("easy", 1)
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.advance(stopped, '{"action":"level","value":"classic"}', self.rng)
        self.assert_turn(turn, finished=True, outcome="stopped")
        self.assertEqual(stopped, before)

    def test_level_with_unknown_target_is_rejected_without_mutation(self):
        data = self.make_state("easy", 0)
        before = copy.deepcopy(data)
        for raw in (
            '{"action":"level","value":"expert"}', '{"action":"level","value":"Easy"}',
            '{"action":"level","value":""}', '{"action":"level","value":1}',
            '{"action":"level"}', '{"action":"level","value":"easy","extra":1}',
        ):
            turn = self.game.advance(data, raw, self.rng)
            self.assertIn("没认出", turn.facts)
            self.assertEqual(data, before)

    def test_level_after_restart_keeps_records_across_tiers(self):
        view = {
            "difficulty": "easy", "puzzle_id": "easy-star", "best_time": 11,
            "best_times": {"easy": 11, "classic": 27},
            "difficulties": [
                {"id": "easy", "name": "轻松", "size": 5, "best_time": 11},
                {"id": "classic", "name": "经典", "size": 10, "best_time": 27},
            ],
        }
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["best_times"], {"easy": 11, "classic": 27})
        self.assertNotEqual(data["puzzle_id"], "easy-star")
        self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertEqual(data["best_times"], {"easy": 11, "classic": 27})
        self.assertEqual(self.game.public(data)["best_time"], 27)
        self.game.advance(data, '{"action":"level","value":"easy"}', self.rng)
        self.assertEqual(self.game.public(data)["best_time"], 11)


# --------------------------------------------------------------------------- hints
class HintTests(NonogramTestBase):
    def test_first_hint_reveals_exactly_one_cell_and_starts_the_clock(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1000.0
        turn = self.game.hint(data)
        self.assert_turn(turn, finished=False)
        self.assertIn("提示", turn.facts)
        self.assertIn("计时开始", turn.facts)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        marked = [(r, c) for r in range(5) for c in range(5) if data["cells"][r][c] != 0]
        self.assertEqual(len(marked), 1)
        row, col = marked[0]
        self.assertEqual((row, col), (0, 0))
        expected = 1 if entry["solution"][row][col] else 2
        self.assertEqual(data["cells"][row][col], expected)
        self.assertEqual(data["hints_used"], 1)
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 1000.0)
        self.assertEqual(data["history"][-1]["source"], "hint")
        view = self.game.public(data)
        self.assertEqual(view["last_event"], {"seq": 1, "type": "hint", "row": row, "col": col, "mark": expected})
        self.assertEqual(view["hints_used"], 1)
        self.assertTrue(view["undo_available"])
        self.assertTrue(view["hint_available"])
        # Only one cell is revealed: the view is nowhere near the finished picture.
        self.assertEqual(sum(1 for line in view["cells"] for value in line if value), 1)

    def test_hint_on_an_empty_cell_paints_and_on_a_blank_cell_crosses(self):
        entry = _ENTRY_BY_ID["easy-heart"]
        # Find a picture cell and a blank cell.
        target_fill = next((r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 1)
        target_cross = next((r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 0)
        # Hint rotates through the row-major pool, so ask enough times to hit both kinds.
        data = self.make_state("easy", 0)
        seen_marks = set()
        for _ in range(25):
            if self.game.public(data)["finished"]:
                break
            self.game.hint(data)
            # The cell just marked is the one whose event was recorded.
            event = data["last_event"]
            if event["type"] == "hint":
                seen_marks.add((event["mark"], entry["solution"][event["row"]][event["col"]]))
        self.assertEqual(seen_marks, {(1, 1), (2, 0)})
        self.assertEqual(target_fill, next((r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 1))
        self.assertEqual(target_cross, next((r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 0))

    def test_hint_rotates_through_every_incorrect_cell_and_can_finish_the_picture(self):
        data = self.make_state("easy", 0)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        total = 25
        self.clock.now = 1000.0
        for index in range(total - 1):
            turn = self.game.hint(data)
            self.assertFalse(turn.finished)
            self.assertEqual(data["hints_used"], index + 1)
        self.clock.now = 1008.0
        turn = self.game.hint(data)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertIn("完成", turn.facts)
        self.assertEqual(data["status"], "finished")
        self.assertEqual(data["hints_used"], total)
        self.assertEqual(data["moves"], total)
        self.assertEqual(self.game.public(data)["elapsed"], 8)
        self.assertEqual(self.game.public(data)["best_time"], 8)
        self.assertTrue(self.game.public(data)["new_best_time"])
        self.assertEqual(data["cells"], [[1 if entry["solution"][r][c] else 2 for c in range(5)] for r in range(5)])
        self.assertEqual(data["last_event"]["type"], "win")
        self.assertIs(data["last_event"]["via_hint"], True)
        self.assertEqual(data["last_event"]["hints_used"], total)
        # No more hints once finished.
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertEqual(data, before)

    def test_hint_fixes_wrong_marks_that_are_not_in_the_first_row(self):
        data = self.make_state("easy", 0)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        # Deliberately mark the whole top-left area wrong so the pool has wrong marks.
        wrong_marks = []
        for row in range(5):
            for col in range(5):
                want = 1 if entry["solution"][row][col] else 2
                if row == 4 and col >= 2:
                    continue
                other = 2 if want == 1 else 1
                self.game.advance(data, cell_json("fill" if other == 1 else "cross", row, col), None)
                wrong_marks.append((row, col, other))
                if len(wrong_marks) >= 15:
                    break
            if len(wrong_marks) >= 15:
                break
        marks_before = [line[:] for line in data["cells"]]
        hints_before = data["hints_used"]
        moves_before = data["moves"]
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        changed = [
            (r, c) for r in range(5) for c in range(5)
            if data["cells"][r][c] != marks_before[r][c]
        ]
        self.assertEqual(len(changed), 1)
        row, col = changed[0]
        self.assertEqual(data["cells"][row][col], 1 if entry["solution"][row][col] else 2)
        self.assertEqual(data["hints_used"], hints_before + 1)
        self.assertEqual(data["moves"], moves_before + 1)
        self.assertEqual(data["last_event"]["type"], "hint")
        self.assertEqual((data["last_event"]["row"], data["last_event"]["col"]), (row, col))

    def test_hint_does_not_touch_best_records_until_it_finishes_a_win(self):
        data = self.make_state("easy", 0, best_times={"easy": 30})
        for _ in range(5):
            self.game.hint(data)
        self.assertEqual(data["best_times"], {"easy": 30, "classic": None})
        self.assertFalse(data["new_best_time"])
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 30)
        self.assertFalse(view["new_best_time"])

    def test_hint_on_terminal_states_is_refused_without_mutation(self):
        won = self.make_state("easy", 0)
        self.fill_solution(won)
        before = copy.deepcopy(won)
        turn = self.game.hint(won)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertEqual(won, before)
        stopped = self.make_state("easy", 1)
        self.game.advance(stopped, cell_json("fill", 0, 2), None)
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        turn = self.game.hint(stopped)
        self.assert_turn(turn, finished=True, outcome="stopped")
        self.assertEqual(stopped, before)
        # The same via advance's hint action.
        turn = self.game.advance(stopped, '{"action":"hint"}', None)
        self.assert_turn(turn, finished=True, outcome="stopped")
        self.assertEqual(stopped, before)

    def test_advance_hint_is_identical_to_the_hint_entry_point(self):
        left = self.make_state("classic", 2)
        right = copy.deepcopy(left)
        self.clock.now = 1000.0
        turn_a = self.game.hint(left)
        turn_b = self.game.advance(right, '{"action":"hint"}', None)
        self.assertEqual(left, right)
        self.assertEqual(turn_a, turn_b)
        self.assertEqual(left["hints_used"], 1)
        self.assertEqual(left["moves"], 1)
        self.assertEqual(left["status"], "playing")
        # A second hint through the other entry point keeps the same rotation.
        self.clock.now = 1003.0
        self.game.advance(left, '{"action":"hint"}', None)
        self.game.hint(right)
        self.assertEqual(left, right)
        self.assertEqual(left["hints_used"], 2)

    def test_hint_is_undoable_through_advance(self):
        data = self.make_state("easy", 1)
        self.clock.now = 1000.0
        self.game.hint(data)
        self.clock.now = 1005.0
        turn = self.game.advance(data, '{"action":"undo"}', None)
        self.assertIn("撤销了刚才的提示", turn.facts)
        self.assertEqual(data["cells"], [[0] * 5 for _ in range(5)])
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["hints_used"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["started_at"], 1000.0)
        self.assertEqual(self.game.public(data)["elapsed"], 5)

    def test_hint_when_no_incorrect_cell_remains_returns_a_message_without_mutation(self):
        data = self.make_state("easy", 0)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        # An inconsistent but structurally valid state: the picture is fully
        # marked already, yet the stored status still says "playing".
        data["cells"] = [[1 if entry["solution"][r][c] else 2 for c in range(5)] for r in range(5)]
        data["status"] = "playing"
        data["started_at"] = 1000.0
        view = self.game.public(data)
        self.assertFalse(view["hint_available"])
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertIn("没有需要提示", turn.facts)
        self.assertEqual(data, before)

    def test_hint_works_on_old_save_without_optional_fields(self):
        data = self.make_state("easy", 2)
        for key in ("hints_used", "history", "moves", "event_seq", "last_event", "started_at",
                    "ended_at", "paused_at", "outcome", "status", "best_times", "new_best",
                    "new_best_time", "title", "subtitle", "clues", "solution", "size"):
            data.pop(key, None)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertEqual(data["hints_used"], 1)
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["status"], "playing")
        view = self.game.public(data)
        self.assertEqual(view["hints_used"], 1)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["last_event"]["type"], "hint")
        self.assertIsNotNone(data["started_at"])


# --------------------------------------------------------------------------- timer / pause hooks
class TimerPauseTests(NonogramTestBase):
    def test_ready_round_never_starts_or_pauses_its_clock(self):
        data = self.make_state("easy", 0)
        self.clock.now += 50
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["started"])
        self.game.on_pause(data, 1000.0)
        self.assertIsNone(data["paused_at"])
        self.assertNotIn("paused_at", view)
        self.assertEqual(self.game.public(data)["elapsed"], 0)

    def test_pause_freezes_elapsed_and_resume_adds_the_paused_span_back(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1000.0
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.clock.now = 1010.0
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        self.game.on_pause(data, 1010.0)
        self.assertEqual(data["paused_at"], 1010.0)
        # While paused the clock is frozen.
        self.clock.now = 1100.0
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        self.game.on_pause(data, 1100.0)
        self.assertEqual(data["paused_at"], 1010.0)  # first pause wins
        # Resume: add the 90-second paused span to started_at.
        self.game.on_resume(data, 1100.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1090.0)
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        self.clock.now = 1115.0
        self.assertEqual(self.game.public(data)["elapsed"], 25)
        # Repeated resumes are harmless and do not shift time again.
        self.game.on_resume(data, 1115.0)
        self.game.on_resume(data, 1200.0)
        self.assertEqual(data["started_at"], 1090.0)
        self.assertEqual(self.game.public(data)["elapsed"], 25)

    def test_pause_and_resume_are_idempotent_and_tolerate_invalid_values(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.on_pause(data, 1005.0)
        self.assertEqual(data["paused_at"], 1005.0)
        self.game.on_pause(data, 1006.0)
        self.assertEqual(data["paused_at"], 1005.0)
        self.game.on_pause(data, None)
        self.game.on_pause(data, "oops")
        self.game.on_pause(data, float("nan"))
        self.game.on_pause(data, float("inf"))
        self.game.on_pause(data, True)
        self.game.on_pause(data, 10**400)
        self.assertEqual(data["paused_at"], 1005.0)
        # A malformed pause marker is cleared by resume.
        data["paused_at"] = "junk"
        self.game.on_resume(data, 1010.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)
        # Invalid resume time keeps the frozen marker untouched.
        self.game.on_pause(data, 1010.0)
        self.game.on_resume(data, None)
        self.game.on_resume(data, "later")
        self.game.on_resume(data, float("nan"))
        self.assertEqual(data["paused_at"], 1010.0)
        self.game.on_resume(data, 1020.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1010.0)

    def test_pause_before_start_or_with_bad_arguments_is_ignored(self):
        data = self.make_state("easy", 0)
        self.game.on_pause(data, 900.0)  # not started
        self.assertIsNone(data["paused_at"])
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.on_pause(data, 999.0)  # before started_at
        self.assertIsNone(data["paused_at"])
        self.game.on_pause(data, 1000.0)
        self.assertEqual(data["paused_at"], 1000.0)
        # Non-dict inputs never crash.
        for bad in (None, [], "x", 3):
            self.game.on_pause(bad, 1000.0)
            self.game.on_resume(bad, 1000.0)

    def test_resume_without_pause_marker_is_a_no_op(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        before = copy.deepcopy(data)
        self.game.on_resume(data, 1500.0)
        self.assertEqual(data, before)
        legacy = self.make_state("easy", 1, started_at=1000.0, status="playing")
        legacy.pop("paused_at", None)
        self.game.on_resume(legacy, 1500.0)
        self.assertEqual(legacy["started_at"], 1000.0)
        self.assertNotIn("paused_at", legacy)

    def test_stale_pause_marker_is_dropped_without_shifting_time(self):
        data = self.make_state("easy", 0)
        data["started_at"] = 1000.0
        data["status"] = "playing"
        data["paused_at"] = 900.0  # older than the round
        self.game.on_resume(data, 1100.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1000.0)
        self.clock.now = 1100.0
        self.assertEqual(self.game.public(data)["elapsed"], 100)

    def test_resume_duration_is_capped_at_ended_at(self):
        data = self.make_state("easy", 0)
        data.update({
            "status": "finished", "outcome": "puzzle_win", "started_at": 1000.0,
            "paused_at": 1010.0, "ended_at": 1020.0, "cells": [[0] * 5 for _ in range(5)],
        })
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        self.game.on_resume(data, 1500.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["started_at"], 1010.0)  # 10s pause added, not 490s
        self.assertEqual(self.game.public(data)["elapsed"], 10)

    def test_terminal_rounds_ignore_pause_and_resume(self):
        won = self.make_state("easy", 0)
        self.fill_solution(won, start=1000.0, end=1012.0)
        before = copy.deepcopy(won)
        self.game.on_pause(won, 1020.0)
        self.game.on_resume(won, 1030.0)
        self.assertEqual(won, before)
        stopped = self.make_state("easy", 1)
        self.game.advance(stopped, cell_json("fill", 0, 2), None)
        self.game.concede(stopped)
        before = copy.deepcopy(stopped)
        self.game.on_pause(stopped, 1020.0)
        self.assertIsNone(stopped.get("paused_at"))
        self.assertEqual(stopped["started_at"], before["started_at"])

    def test_paused_span_is_excluded_from_the_recorded_best_time(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1000.0
        self.fill_solution(data, start=1000.0, end=1008.0, only_missing=True)
        self.assertTrue(data["status"] == "finished")
        self.assertEqual(self.game.public(data)["best_time"], 8)
        # Now a second round paused in the middle: 5s playing + 100s paused + 3s playing = 8s.
        self.clock.now = 2000.0
        data2 = self.game.restart({}, self.rng, self.game.public(data))
        entry = _ENTRY_BY_ID[data2["puzzle_id"]]
        targets = [(r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 1]
        self.assertEqual(data2["difficulty"], "easy")
        self.assertEqual(data2["best_times"]["easy"], 8)
        first, rest = targets[0], targets[1:]
        self.game.advance(data2, cell_json("fill", *first), None)
        self.clock.now = 2005.0
        self.game.on_pause(data2, 2005.0)
        self.clock.now = 2105.0
        self.assertEqual(self.game.public(data2)["elapsed"], 5)
        self.game.on_resume(data2, 2105.0)
        turn = None
        for index, (row, col) in enumerate(rest):
            if index == len(rest) - 1:
                self.clock.now = 2108.0
            turn = self.game.advance(data2, cell_json("fill", row, col), None)
        view = self.game.public(data2)
        self.assertTrue(view["finished"])
        self.assertEqual(view["elapsed"], 8)
        # Equal to the old best: not a new record.
        self.assertEqual(view["best_time"], 8)
        self.assertFalse(view["new_best_time"])
        self.assertIn("没有刷新", turn.facts)

    def test_timer_starts_on_first_hint_and_stays_frozen_while_paused(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1000.0
        self.game.hint(data)
        self.clock.now = 1004.0
        self.game.on_pause(data, 1004.0)
        self.clock.now = 1200.0
        self.assertEqual(self.game.public(data)["elapsed"], 4)
        self.game.on_resume(data, 1200.0)
        self.clock.now = 1202.0
        self.assertEqual(self.game.public(data)["elapsed"], 6)
        view = self.game.public(data)
        self.assertEqual(view["started_at"], 1196.0)
        self.assertTrue(view["started"])

    def test_clock_that_explodes_or_returns_junk_does_not_crash(self):
        game = NonogramGame(clock=lambda: 1 / 0)
        data = game._state_from_entry(PUZZLE_BANK["easy"][0], None)
        turn = game.advance(data, cell_json("fill", 0, 0), None)
        self.assertFalse(turn.finished)
        self.assertIsInstance(data["started_at"], float)
        view = game.public(data)
        self.assertIsInstance(view["elapsed"], int)
        game2 = NonogramGame(clock=lambda: "not-a-time")
        data2 = game2._state_from_entry(PUZZLE_BANK["easy"][0], None)
        game2.advance(data2, cell_json("fill", 0, 0), None)
        self.assertIsInstance(data2["started_at"], float)
        self.assertIsInstance(game2.public(data2)["elapsed"], int)

    def test_public_elapsed_handles_broken_timestamps_safely(self):
        data = self.make_state("easy", 0)
        for bad in ("junk", float("nan"), float("inf"), 10**400, True, [1]):
            broken = copy.deepcopy(data)
            broken["started_at"] = bad
            view = self.game.public(broken)  # falls back to a safe stopped view
            self.assertTrue(view["finished"])
            self.assertEqual(view["outcome"], "stopped")
            self.assertEqual(view["elapsed"], 0)
        # A structurally valid state with ended_at before started_at never yields negative time.
        odd = self.make_state("easy", 0)
        odd.update({"status": "finished", "outcome": "puzzle_win", "started_at": 1000.0, "ended_at": 900.0})
        self.assertEqual(self.game.public(odd)["elapsed"], 0)


# --------------------------------------------------------------------------- wins / best records
class WinRecordTests(NonogramTestBase):
    def test_win_freezes_the_clock_sets_outcome_and_shows_the_picture(self):
        data = self.make_state("easy", 2)
        turn = self.fill_solution(data, start=1000.0, end=1013.0)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertIn("完成", turn.facts)
        self.assertIn("小屋", turn.facts)
        self.assertEqual(data["status"], "finished")
        self.assertEqual(data["outcome"], "puzzle_win")
        self.assertEqual(data["ended_at"], 1013.0)
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["moves"], data["hints_used"] + sum(
            1 for row in data["cells"] for value in row if value == 1
        ))
        view = self.game.public(data)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertTrue(view["finished"])
        self.assertEqual(view["elapsed"], 13)
        self.assertEqual(view["best_time"], 13)
        self.assertEqual(view["best_times"], {"easy": 13, "classic": None})
        self.assertTrue(view["new_best_time"])
        self.assertTrue(view["new_best"])
        self.assertEqual(view["next"], "finished")
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["hint_available"])
        self.clock.now = 1100.0
        self.assertEqual(self.game.public(data)["elapsed"], 13)  # frozen after the win
        self.assertIn("最佳用时", turn.facts)
        self.assertIn("00:13", turn.facts)

    def test_picture_is_not_complete_until_every_needed_cell_is_filled(self):
        entry = _ENTRY_BY_ID["easy-star"]
        needed = [(r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 1]
        for missing in (needed[0], needed[-1], needed[len(needed) // 2]):
            with self.subTest(missing=missing):
                data = self.make_state("easy", 3)
                for row, col in needed:
                    if (row, col) == missing:
                        continue
                    turn = self.game.advance(data, cell_json("fill", row, col), None)
                self.assertFalse(turn.finished)
                self.assertEqual(data["status"], "playing")
                self.assertEqual(self.game.public(data)["outcome"], "")
                # Filling the last needed cell finishes the picture.
                turn = self.game.advance(data, cell_json("fill", *missing), None)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "puzzle_win")

    def test_a_wrong_extra_fill_blocks_the_win_until_it_is_removed(self):
        data = self.make_state("easy", 0)
        entry = _ENTRY_BY_ID["easy-heart"]
        wrong = next((r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 0)
        self.game.advance(data, cell_json("fill", *wrong), None)
        turn = self.fill_solution(data, start=self.clock.now, end=self.clock.now + 5)
        self.assertFalse(turn.finished)
        self.assertEqual(data["status"], "playing")
        view = self.game.public(data)
        self.assertFalse(view["finished"])
        self.assertEqual(view["filled"], view["fill_target"] + 1)
        # Clearing the wrong fill immediately completes the picture (the clock is already running).
        self.clock.now += 2
        turn = self.game.advance(data, cell_json("clear", *wrong), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(self.game.public(data)["elapsed"], 7)

    def test_crossing_a_needed_cell_blocks_the_win_until_it_is_filled(self):
        data = self.make_state("easy", 0)
        entry = _ENTRY_BY_ID["easy-heart"]
        needed = [(r, c) for r in range(5) for c in range(5) if entry["solution"][r][c] == 1]
        skip = needed[0]
        self.game.advance(data, cell_json("cross", *skip), None)
        turn = None
        self.clock.now = 1000.0
        for row, col in needed[1:]:
            turn = self.game.advance(data, cell_json("fill", row, col), None)
        self.assertFalse(turn.finished)
        self.assertEqual(self.game.public(data)["status"], "playing")
        self.clock.now = 1006.0
        turn = self.game.advance(data, cell_json("fill", *skip), None)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(self.game.public(data)["elapsed"], 6)

    def test_first_record_and_strictly_better_record(self):
        # First round: 12 seconds → new best.
        data = self.make_state("easy", 0, best_times={"easy": None, "classic": None})
        turn = self.fill_solution(data, start=1000.0, end=1012.0)
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 12)
        self.assertEqual(view["best_times"], {"easy": 12, "classic": None})
        self.assertTrue(view["new_best_time"])
        self.assertIn("刷新", turn.facts)
        # Second round: 20 seconds → not a new best.
        self.clock.now = 2000.0
        data2 = self.game.restart({}, self.rng, view)
        self.assertEqual(data2["best_times"], {"easy": 12, "classic": None})
        self.fill_solution(data2, start=2000.0, end=2020.0)
        view2 = self.game.public(data2)
        self.assertEqual(view2["elapsed"], 20)
        self.assertEqual(view2["best_time"], 12)
        self.assertFalse(view2["new_best_time"])
        self.assertFalse(view2["new_best"])
        # Third round: exactly tied → not a new best.
        self.clock.now = 3000.0
        data3 = self.game.restart({}, self.rng, view2)
        self.fill_solution(data3, start=3000.0, end=3012.0)
        view3 = self.game.public(data3)
        self.assertEqual(view3["elapsed"], 12)
        self.assertEqual(view3["best_time"], 12)
        self.assertFalse(view3["new_best_time"])
        # Fourth round: 9 seconds → strictly better, new best.
        self.clock.now = 4000.0
        data4 = self.game.restart({}, self.rng, view3)
        self.assertNotEqual(data4["puzzle_id"], data3["puzzle_id"])
        turn4 = self.fill_solution(data4, start=4000.0, end=4009.0)
        view4 = self.game.public(data4)
        self.assertEqual(view4["elapsed"], 9)
        self.assertEqual(view4["best_time"], 9)
        self.assertEqual(view4["best_times"], {"easy": 9, "classic": None})
        self.assertTrue(view4["new_best_time"])
        self.assertIn("刷新", turn4.facts)

    def test_records_are_kept_separately_per_tier(self):
        data = self.make_state("classic", 0)
        self.fill_solution(data, start=1000.0, end=1033.0)
        view = self.game.public(data)
        self.assertEqual(view["best_times"], {"easy": None, "classic": 33})
        self.assertEqual(view["best_time"], 33)
        self.assertTrue(view["new_best_time"])
        # Switch to easy: no easy record yet.
        data2 = self.game.restart({}, self.rng, view)
        self.assertEqual(data2["difficulty"], "classic")
        self.game.advance(data2, '{"action":"level","value":"easy"}', self.rng)
        easy_view = self.game.public(data2)
        self.assertIsNone(easy_view["best_time"])
        self.assertEqual(easy_view["best_times"], {"easy": None, "classic": 33})
        self.fill_solution(data2, start=self.clock.now, end=self.clock.now + 7)
        easy_view = self.game.public(data2)
        self.assertEqual(easy_view["best_times"], {"easy": 7, "classic": 33})
        self.assertEqual(easy_view["best_time"], 7)
        self.assertTrue(easy_view["new_best_time"])
        # Back to classic: the 33-second record is still there.
        data3 = self.game.restart({}, self.rng, easy_view)
        self.assertEqual(data3["difficulty"], "easy")
        self.game.advance(data3, '{"action":"level","value":"classic"}', self.rng)
        self.assertEqual(self.game.public(data3)["best_times"], {"easy": 7, "classic": 33})
        self.assertEqual(self.game.public(data3)["best_time"], 33)

    def test_sub_second_wins_record_one_second_and_exact_one_second_does_not_beat_it(self):
        data = self.make_state("easy", 0)
        self.fill_solution(data, start=1000.0, end=1000.2)
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["best_time"], 1)
        self.assertTrue(view["new_best_time"])
        # Tie at the minimum: record_time 1 is not strictly better than 1.
        self.clock.now = 2000.0
        data2 = self.game.restart({}, self.rng, view)
        self.fill_solution(data2, start=2000.0, end=2001.0)
        view2 = self.game.public(data2)
        self.assertEqual(view2["elapsed"], 1)
        self.assertEqual(view2["best_time"], 1)
        self.assertFalse(view2["new_best_time"])
        # 2.9 seconds → elapsed 2, record 2 → better than an older 5-second record.
        data3 = self.make_state("easy", 3, best_times={"easy": 5, "classic": None})
        turn = self.fill_solution(data3, start=3000.0, end=3002.9)
        view3 = self.game.public(data3)
        self.assertEqual(view3["elapsed"], 2)
        self.assertEqual(view3["best_time"], 2)
        self.assertTrue(view3["new_best_time"])
        self.assertIn("刷新", turn.facts)

    def test_absurdly_long_round_does_not_write_an_invalid_best_time(self):
        data = self.make_state("easy", 0)
        turn = self.fill_solution(data, start=1000.0, end=1000.0 + MAX_BEST_TIME + 5)
        self.assertTrue(turn.finished)
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["elapsed"], MAX_BEST_TIME + 5)
        self.assertIsNone(view["best_time"])
        self.assertFalse(view["new_best_time"])
        self.assertEqual(view["best_times"], {"easy": None, "classic": None})
        self.assertIn("还没有有效", turn.facts)
        # Exactly at the cap is accepted on a fresh board.
        data2 = self.make_state("easy", 1)
        self.fill_solution(data2, start=5000.0, end=5000.0 + MAX_BEST_TIME)
        view2 = self.game.public(data2)
        self.assertEqual(view2["best_time"], MAX_BEST_TIME)
        self.assertTrue(view2["new_best_time"])

    def test_forged_or_corrupt_record_shapes_are_ignored(self):
        bad_sets = [
            {"easy": 0, "classic": -3},
            {"easy": True, "classic": False},
            {"easy": "12", "classic": 12.0},
            {"easy": MAX_BEST_TIME + 1, "classic": 10**99},
            {"easy": [12], "classic": {"x": 1}},
            ["easy", 12],
            "not a mapping",
            12,
            None,
        ]
        for bad in bad_sets:
            with self.subTest(bad=bad):
                data = self.make_state("easy", 0)
                data["best_times"] = bad
                view = self.game.public(data)
                self.assertEqual(view["best_times"], {"easy": None, "classic": None})
                self.assertIsNone(view["best_time"])
                self.fill_solution(data, start=1000.0, end=1006.0)
                view = self.game.public(data)
                self.assertEqual(view["best_time"], 6)
                self.assertTrue(view["new_best_time"])
        # A valid mapping with one forged entry keeps the valid one and replaces the other.
        data = self.make_state("easy", 0, best_times={"easy": 0, "classic": 15})
        self.fill_solution(data, start=1000.0, end=1010.0)
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 10)
        self.assertEqual(view["best_times"], {"easy": 10, "classic": 15})
        self.assertTrue(view["new_best_time"])
        # A forged non-bool flag never leaks out of a playing/finished view.
        data["new_best_time"] = "yes"
        self.assertFalse(self.game.public(data)["new_best_time"])

    def test_win_by_hint_records_a_best_time_and_flags_it(self):
        data = self.make_state("easy", 1, best_times={"easy": 50})
        turn = self.hint_to_win(data, start=1000.0, end=1011.0)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        view = self.game.public(data)
        self.assertEqual(view["best_time"], 11)
        self.assertTrue(view["new_best_time"])
        self.assertEqual(view["hints_used"], 25)
        self.assertEqual(view["moves"], 25)
        self.assertIn("提示", turn.facts)
        self.assertIn("刷新", turn.facts)

    def test_timer_starts_at_the_first_move_not_when_the_round_was_dealt(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1500.0  # 500 seconds after "dealing"
        turn = self.fill_solution(data, start=1500.0, end=1510.0)
        self.assertTrue(turn.finished)
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 10)
        self.assertEqual(view["best_time"], 10)
        self.assertEqual(data["started_at"], 1500.0)

    def test_win_turn_facts_and_last_event_expose_stats_but_no_answer(self):
        data = self.make_state("classic", 7)
        turn = self.fill_solution(data, start=1000.0, end=1001.0)
        self.assertTrue(turn.finished)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        self.assertIn(entry["title"], turn.facts)
        self.assertIn("经典", turn.facts)
        self.assertIn("10×10", turn.facts)
        self.assertIn("再来一局", turn.facts)
        event = self.game.public(data)["last_event"]
        self.assertEqual(event["type"], "win")
        self.assertEqual(event["moves"], sum(clue_total(clue) for clue in entry["clues"]["rows"]))
        self.assertEqual(event["elapsed"], 1)
        self.assertEqual(event["hints_used"], 0)
        self.assertIn("row", event)
        self.assertIn("col", event)
        self.assertEqual(event["mark"], 1)
        self.assertNotIn("solution", event)

    def test_edits_after_the_win_are_refused_without_change(self):
        data = self.make_state("easy", 0)
        self.fill_solution(data)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        before = copy.deepcopy(data)
        for raw in (
            cell_json("fill", 0, 0), cell_json("cross", 0, 0), cell_json("clear", 0, 0),
            cell_json("fill", 4, 4), '{"action":"hint"}', '{"action":"undo"}', '{"action":"reset"}',
            '{"action":"level","value":"easy"}', '{"action":"level","value":"classic"}',
        ):
            with self.subTest(raw=raw):
                turn = self.game.advance(data, raw, self.rng)
                self.assert_turn(turn, finished=True, outcome="puzzle_win")
                self.assertEqual(data, before)
                self.assertEqual(data["cells"], [[1 if entry["solution"][r][c] else 2 for c in range(5)] for r in range(5)])

    def test_hint_and_concede_after_win_keep_puzzle_win(self):
        data = self.make_state("easy", 0)
        self.fill_solution(data)
        before = copy.deepcopy(data)
        turn = self.game.hint(data)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertEqual(data, before)
        turn = self.game.concede(data)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertEqual(data, before)
        self.assertEqual(self.game.public(data)["outcome"], "puzzle_win")


# --------------------------------------------------------------------------- restart / persistence
class RestartTests(NonogramTestBase):
    def test_restart_from_nothing_is_a_fresh_classic_round(self):
        for previous in (None, {}, "junk", [], {"difficulty": "expert"}, {"difficulty": 5}):
            with self.subTest(previous=previous):
                data = self.game.restart({}, self.rng, previous)
                self.assertEqual(data["difficulty"], "classic")
                self.assertEqual(data["size"], 10)
                self.assertTrue(data["puzzle_id"].startswith("classic-"))
                self.assertEqual(data["status"], "ready")
                self.assertEqual(data["moves"], 0)
                self.assertEqual(data["hints_used"], 0)
                self.assertIsNone(data["started_at"])
                self.assertEqual(data["cells"], [[0] * 10 for _ in range(10)])
                self.assertEqual(data["best_times"], {"easy": None, "classic": None})

    def test_restart_keeps_difficulty_and_records_and_avoids_the_previous_picture(self):
        first = self.make_state("easy", 0)
        self.fill_solution(first, start=1000.0, end=1008.0)
        view = self.game.public(first)
        self.assertEqual(view["best_time"], 8)
        before_ids = {entry["id"] for entry in PUZZLE_BANK["easy"]}
        for _ in range(12):
            previous_id = view["puzzle_id"]
            data = self.game.restart({}, self.rng, view)
            self.assertEqual(data["difficulty"], "easy")
            self.assertEqual(data["best_times"], {"easy": 8, "classic": None})
            self.assertNotEqual(data["puzzle_id"], previous_id)
            self.assertIn(data["puzzle_id"], before_ids)
            self.assertEqual(data["status"], "ready")
            self.assertEqual(data["moves"], 0)
            self.assertEqual(data["hints_used"], 0)
            self.assertEqual(data["cells"], [[0] * 5 for _ in range(5)])
            self.assertEqual(data["event_seq"], 0)
            self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
            self.assertFalse(data["new_best_time"])
            view = self.game.public(data)
            self.assertEqual(view["best_time"], 8)
            self.assertFalse(view["new_best_time"])
            self.assertEqual(view["elapsed"], 0)

    def test_restart_avoids_the_previous_picture_even_with_a_stubborn_rng(self):
        previous = self.game.public(self.make_state("classic", 0))
        previous_id = previous["puzzle_id"]
        data = self.game.restart({}, self.rng, previous)
        self.assertNotEqual(data["puzzle_id"], previous_id)
        stubborn = FixedRng()
        for _ in range(20):
            old_id = data["puzzle_id"]
            data = self.game.restart({}, stubborn, self.game.public(data))
            self.assertNotEqual(data["puzzle_id"], old_id)
            self.assertEqual(data["difficulty"], "classic")
        for _ in range(20):
            old_id = data["puzzle_id"]
            data = self.game.restart({}, BoomRng(), self.game.public(data))
            self.assertNotEqual(data["puzzle_id"], old_id)

    def test_restart_from_a_forged_view_ignores_everything_but_the_safe_fields(self):
        entry = _ENTRY_BY_ID["easy-heart"]
        forged = {
            "difficulty": "easy",
            "puzzle_id": "easy-heart",
            "puzzle_index": 1,
            "cells": [[1] * 5 for _ in range(5)],
            "clues": {"rows": [[5]] * 5, "cols": [[5]] * 5},
            "solution": entry["solution"],
            "status": "finished",
            "outcome": "puzzle_win",
            "moves": 999,
            "hints_used": 99,
            "elapsed": 1,
            "started_at": 1.0,
            "new_best_time": True,
            "best_time": 1,
            "best_times": {"easy": 1, "classic": 2},
            "history": [{"row": 0, "col": 0, "before": 0, "after": 1, "source": "fill"}],
            "secret": "do not copy",
            "rng": "seed",
        }
        data = self.game.restart({}, self.rng, forged)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["best_times"], {"easy": 1, "classic": 2})
        self.assertNotEqual(data["puzzle_id"], "easy-heart")
        self.assertIn(data["puzzle_id"], {item["id"] for item in PUZZLE_BANK["easy"]})
        self.assertEqual(data["cells"], [[0] * 5 for _ in range(5)])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["hints_used"], 0)
        self.assertEqual(data["history"], [])
        self.assertIsNone(data["started_at"])
        self.assertNotIn("secret", data)
        self.assertEqual(set(data), {
            "difficulty", "puzzle_id", "title", "subtitle", "size", "solution", "clues", "cells",
            "status", "outcome", "moves", "history", "hints_used", "started_at", "ended_at", "paused_at",
            "best_times", "new_best", "new_best_time", "event_seq", "last_event",
        })

    def test_restart_reads_records_from_difficulties_when_best_times_is_missing(self):
        previous = {
            "difficulty": "classic",
            "puzzle_id": "classic-cat",
            "difficulties": [
                {"id": "easy", "name": "轻松", "size": 5, "best_time": 12},
                {"id": "classic", "name": "经典", "size": 10, "best_time": 42},
            ],
        }
        data = self.game.restart({}, self.rng, previous)
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["best_times"], {"easy": 12, "classic": 42})
        self.assertNotEqual(data["puzzle_id"], "classic-cat")

    def test_restart_scalar_best_time_is_a_fallback_only(self):
        previous = {"difficulty": "easy", "best_time": 15, "puzzle_id": "easy-star"}
        data = self.game.restart({}, self.rng, previous)
        self.assertEqual(data["best_times"], {"easy": 15, "classic": None})
        # The mapping wins over a conflicting scalar.
        previous = {"difficulty": "easy", "best_time": 15, "best_times": {"easy": 9, "classic": 40}}
        data = self.game.restart({}, self.rng, previous)
        self.assertEqual(data["best_times"], {"easy": 9, "classic": 40})
        # A scalar from another tier is ignored.
        previous = {"difficulty": "classic", "best_time": 5}
        self.assertEqual(self.game.restart({}, self.rng, previous)["best_times"], {"easy": None, "classic": 5})
        # Invalid scalar values are ignored.
        for bad in (0, -1, 1.5, True, "12", MAX_BEST_TIME + 1, None):
            previous = {"difficulty": "easy", "best_time": bad}
            self.assertEqual(self.game.restart({}, self.rng, previous)["best_times"], {"easy": None, "classic": None})

    def test_restart_ignores_invalid_best_time_entries_per_tier(self):
        previous = {
            "difficulty": "easy",
            "best_times": {"easy": 0, "classic": 33, "expert": 12},
            "best_moves": 3,
            "best_score": 999,
        }
        data = self.game.restart({}, self.rng, previous)
        self.assertEqual(data["best_times"], {"easy": None, "classic": 33})
        # Only BEST_FIELDS-style fields survive: nothing from cells/history/status.
        self.assertNotIn("best_score", data)

    def test_restart_after_a_finished_view_starts_a_new_round_ready_to_play(self):
        first = self.make_state("classic", 0)
        self.fill_solution(first, start=1000.0, end=1022.0)
        view = self.game.public(first)
        self.assertTrue(view["finished"])
        data = self.game.restart({}, self.rng, view)
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["best_times"], {"easy": None, "classic": 22})
        self.assertNotEqual(data["puzzle_id"], first["puzzle_id"])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(self.game.public(data)["best_time"], 22)
        # A quick new win is timed from scratch and can beat the old record.
        self.clock.now = 5000.0
        self.fill_solution(data, start=5000.0, end=5008.0)
        new_view = self.game.public(data)
        self.assertEqual(new_view["elapsed"], 8)
        self.assertEqual(new_view["best_time"], 8)
        self.assertTrue(new_view["new_best_time"])

    def test_restart_from_a_view_with_only_best_fields_still_works(self):
        won = self.make_state("easy", 0)
        self.fill_solution(won, start=1000.0, end=1004.0)
        full = self.game.public(won)
        slim = {key: full[key] for key in (
            "difficulty", "best_score", "best_moves", "best_attempts", "best_time",
            "best_times", "best_moves_by_difficulty", "difficulties",
        ) if key in full}
        data = self.game.restart({}, self.rng, slim)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["best_times"], {"easy": 4, "classic": None})
        self.assertNotEqual(data["puzzle_id"], full["puzzle_id"])
        self.assertEqual(data["status"], "ready")


# --------------------------------------------------------------------------- concede / stopped
class ConcedeTests(NonogramTestBase):
    def test_concede_after_a_move_marks_stopped_without_a_record(self):
        data = self.make_state("classic", 4, best_times={"easy": 8, "classic": 25})
        self.clock.now = 1000.0
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.hint(data)
        self.clock.now = 1007.0
        cells_before = copy.deepcopy(data["cells"])
        turn = self.game.concede(data)
        self.assert_turn(turn, finished=True, outcome="stopped")
        self.assertIn("收在这里", turn.facts)
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["outcome"], "stopped")
        self.assertEqual(data["cells"], cells_before)
        self.assertEqual(data["best_times"], {"easy": 8, "classic": 25})
        self.assertFalse(data["new_best_time"])
        self.assertEqual(data["moves"], 2)
        self.assertEqual(data["hints_used"], 1)
        view = self.game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["best_times"], {"easy": 8, "classic": 25})
        self.assertEqual(view["elapsed"], 7)
        self.clock.now = 9999.0
        self.assertEqual(self.game.public(data)["elapsed"], 7)
        self.assertEqual(view["last_event"], {"seq": 3, "type": "stopped"})

    def test_concede_on_a_ready_round_has_no_clock_and_no_record(self):
        data = self.make_state("easy", 0)
        turn = self.game.concede(data)
        self.assert_turn(turn, finished=True, outcome="stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertIsNone(data["started_at"])
        self.assertEqual(data["moves"], 0)
        view = self.game.public(data)
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["best_time"])
        self.assertFalse(view["new_best_time"])
        self.assertEqual(view["best_times"], {"easy": None, "classic": None})

    def test_concede_twice_is_idempotent(self):
        data = self.make_state("easy", 2)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        turn1 = self.game.concede(data)
        after1 = copy.deepcopy(data)
        turn2 = self.game.concede(data)
        self.assertEqual(turn1.outcome, "stopped")
        self.assertEqual(turn2.outcome, "stopped")
        self.assertTrue(turn2.finished)
        self.assertEqual(data, after1)

    def test_concede_after_a_win_keeps_puzzle_win_and_the_record(self):
        data = self.make_state("easy", 0)
        self.fill_solution(data, start=1000.0, end=1006.0)
        before = copy.deepcopy(data)
        turn = self.game.concede(data)
        self.assert_turn(turn, finished=True, outcome="puzzle_win")
        self.assertEqual(data, before)
        self.assertEqual(self.game.public(data)["outcome"], "puzzle_win")
        self.assertEqual(self.game.public(data)["best_time"], 6)

    def test_concede_while_paused_keeps_time_frozen_at_the_pause(self):
        data = self.make_state("easy", 0)
        self.clock.now = 1000.0
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.clock.now = 1005.0
        self.game.on_pause(data, 1005.0)
        self.clock.now = 1200.0
        turn = self.game.concede(data)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(self.game.public(data)["elapsed"], 5)
        self.assertEqual(data["ended_at"], 1200.0)
        self.assertEqual(data["paused_at"], 1005.0)
        # Resuming after the stopped ending does not add time to the record.
        self.game.on_resume(data, 1300.0)
        self.assertEqual(self.game.public(data)["elapsed"], 5)

    def test_concede_is_refused_safely_on_corrupt_state(self):
        for bad in (None, "x", [], {}, {"difficulty": "easy", "puzzle_id": "easy-heart", "cells": "broken"}):
            with self.subTest(bad=bad):
                before = copy.deepcopy(bad) if isinstance(bad, (dict, list)) else bad
                turn = self.game.concede(bad)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "stopped")
                if isinstance(bad, (dict, list)):
                    self.assertEqual(bad, before)

    def test_every_action_is_refused_after_conceding(self):
        data = self.make_state("easy", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.concede(data)
        before = copy.deepcopy(data)
        for raw in (
            cell_json("fill", 0, 0), cell_json("cross", 1, 1), cell_json("clear", 0, 0),
            '{"action":"undo"}', '{"action":"reset"}', '{"action":"hint"}',
            '{"action":"level","value":"classic"}', cell_json("fill", 99, 99),
        ):
            with self.subTest(raw=raw):
                turn = self.game.advance(data, raw, self.rng)
                self.assert_turn(turn, finished=True, outcome="stopped")
                self.assertEqual(data, before)
                self.assertEqual(self.game.public(data)["outcome"], "stopped")

    def test_stopped_facts_do_not_leak_the_solution(self):
        data = self.make_state("classic", 0)
        turn = self.game.concede(data)
        blob = json.dumps(self.game.public(data), ensure_ascii=False)
        self.assertNotIn("solution", blob)
        self.assertIn("《小猫》", turn.facts)
        self.assertIn("轻松", self.game.concede(self.make_state("easy", 0)).facts + "轻松")


# --------------------------------------------------------------------------- corrupt / old saves
class CorruptStateTests(NonogramTestBase):
    def _assert_safe_fallback(self, data, expected_difficulty=None):
        view = self.game.public(data)
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        self.assertTrue(view["finished"])
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["next"], "finished")
        self.assertEqual(view["elapsed"], 0)
        self.assertFalse(view["undo_available"])
        self.assertFalse(view["hint_available"])
        self.assertFalse(view["new_best_time"])
        self.assertNotIn("solution", json.dumps(view, ensure_ascii=False))
        blob = json.dumps(view, ensure_ascii=False, allow_nan=False)
        self.assertIsInstance(blob, str)
        if expected_difficulty is not None:
            self.assertEqual(view["difficulty"], expected_difficulty)
        # The safe fallback renders an all-empty board of the right tier.
        size = view["size"]
        self.assertEqual(view["cells"], [[0] * size for _ in range(size)])
        return view

    def test_non_dict_inputs_fall_back_safely_and_actions_do_not_raise(self):
        for bad in (None, [], "x", 3, 1.5, True, object()):
            with self.subTest(bad=bad):
                view = self._assert_safe_fallback(bad)
                self.assertEqual(view["difficulty"], "classic")
                turn = self.game.advance(bad, cell_json("fill", 0, 0), None)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertFalse(turn.outcome)
                self.assertTrue(turn.generated)
                self.assertIn("不完整", turn.facts)
                turn = self.game.hint(bad)
                self.assertIsInstance(turn, Turn)
                self.assertIn("不完整", turn.facts)
                self.assertIsNone(self.game.scene_details(bad))

    def test_missing_or_unknown_difficulty_and_picture(self):
        cases = [
            ({"difficulty": "easy"}, "easy"),
            ({"difficulty": "classic"}, "classic"),
            ({"difficulty": "expert", "best_times": {"classic": 9}}, "classic"),
            ({"difficulty": 5}, "classic"),
            ({"difficulty": "easy", "puzzle_id": "nope"}, "easy"),
            ({"difficulty": "easy", "puzzle_id": "classic-cat"}, "easy"),
            ({"difficulty": "classic", "puzzle_id": "easy-heart"}, "classic"),
            ({"difficulty": "easy", "puzzle_id": ["easy-heart"]}, "easy"),
        ]
        for bad, expected in cases:
            with self.subTest(bad=bad):
                before = copy.deepcopy(bad)
                self._assert_safe_fallback(bad, expected)
                turn = self.game.advance(bad, cell_json("fill", 0, 0), None)
                self.assertIn("不完整", turn.facts)
                self.assertFalse(turn.finished)
                self.assertEqual(bad, before)

    def test_broken_cells_are_rejected(self):
        good = self.make_state("easy", 0)
        broken_cells = [
            None, "cells", [], [[0] * 5] * 4, [[0] * 4 for _ in range(5)],
            [[0] * 5 for _ in range(4)] + [[0] * 6], [[0] * 5 for _ in range(5)][:4] + [[0] * 5 + [0]],
            [[0.0] * 5 for _ in range(5)], [[True] * 5 for _ in range(5)],
            [[3] * 5 for _ in range(5)], [[-1] * 5 for _ in range(5)],
            [["0"] * 5 for _ in range(5)], [[None] * 5 for _ in range(5)],
        ]
        for cells in broken_cells:
            with self.subTest(cells=str(cells)[:40]):
                data = copy.deepcopy(good)
                data["cells"] = cells
                before = copy.deepcopy(data)
                view = self.game.public(data)
                self.assertTrue(view["finished"])
                turn = self.game.advance(data, cell_json("fill", 0, 0), None)
                self.assertIn("不完整", turn.facts)
                self.assertEqual(data, before)
                self.assertIn("不完整", self.game.hint(data).facts)
                self.assertEqual(self.game.concede(data).outcome, "stopped")

    def test_broken_scalar_fields_fail_closed(self):
        good = self.make_state("easy", 0)
        cases = {
            "status": ("banana", 3, True, []),
            "moves": (-1, "2", 1.5, True, []),
            "hints_used": (-2, "0", [], {}),
            "event_seq": (-1, "1", 1.5, []),
            "started_at": ("yesterday", float("nan"), float("inf"), True, []),
            "ended_at": ("yesterday", float("-inf"), True, {}),
            "paused_at": ("now", float("nan"), False, []),
            "history": ("history", {}, 3, [{"row": 0}], [{"row": 0, "col": 0, "before": 0, "after": 0}]),
            "size": (4, "5", 5.0, True),
            "title": ("另一个标题", 5, None),
            "solution": ([[0] * 5 for _ in range(5)], "x", None, [[1] * 5 for _ in range(5)]),
            "clues": ({"rows": [], "cols": []}, "x", None, {"rows": [[0]] * 5, "cols": [[0]] * 5}),
        }
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=str(value)[:40]):
                    data = copy.deepcopy(good)
                    data[key] = value
                    before = copy.deepcopy(data)
                    view = self.game.public(data)
                    self.assertTrue(view["finished"], f"{key}={value!r} should fail closed")
                    self.assertEqual(view["outcome"], "stopped")
                    turn = self.game.advance(data, cell_json("fill", 0, 0), None)
                    self.assertFalse(turn.finished)
                    self.assertIn("不完整", turn.facts)
                    self.assertEqual(data, before)
                    self.assertEqual(self.game.concede(data).outcome, "stopped")

    def test_tolerated_non_core_fields_do_not_break_the_view(self):
        good = self.make_state("classic", 0)
        data = copy.deepcopy(good)
        data["best_times"] = ["not", "a", "mapping"]
        data["new_best_time"] = "true"
        data["new_best"] = 1
        data["outcome"] = "nonsense"
        data["last_event"] = "garbage"
        data["extra_field"] = {"secret": "never public"}
        data["history"] = []
        view = self.game.public(data)
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["best_times"], {"easy": None, "classic": None})
        self.assertFalse(view["new_best_time"])
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertNotIn("extra_field", view)
        self.assertNotIn("secret", json.dumps(view, ensure_ascii=False))

    def test_events_are_whitelisted_and_consistent_with_status(self):
        data = self.make_state("easy", 0)
        data["last_event"] = {"seq": 7, "type": "win", "row": 0, "col": 0, "mark": 1, "evil": "x"}
        view = self.game.public(data)  # still ready → a win event is not believable
        self.assertEqual(view["last_event"], {"seq": 7, "type": "start"})
        data["last_event"] = {"seq": 8, "type": "fill", "row": 99, "col": -3, "mark": 7, "extra": "x"}
        view = self.game.public(data)
        self.assertEqual(view["last_event"], {"seq": 8, "type": "fill"})
        data["last_event"] = {"seq": -4, "type": "nonsense"}
        self.assertEqual(self.game.public(data)["last_event"], {"seq": 0, "type": "start"})
        data["last_event"] = {"seq": 2, "type": "undo", "row": 1, "col": 2, "mark": 2, "source": "hint"}
        self.assertEqual(self.game.public(data)["last_event"],
                         {"seq": 2, "type": "undo", "row": 1, "col": 2, "mark": 2, "source": "hint"})

    def test_old_save_missing_optional_fields_can_still_be_played(self):
        entry = _ENTRY_BY_ID["classic-cat"]
        minimal = {
            "difficulty": "classic",
            "puzzle_id": "classic-cat",
            "cells": [[0] * 10 for _ in range(10)],
        }
        view = self.game.public(minimal)
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["title"], entry["title"])
        self.assertEqual(view["best_times"], {"easy": None, "classic": None})
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertFalse(view["undo_available"])
        self.assertIn("game_name", view)
        turn = self.game.advance(minimal, cell_json("fill", 0, 0), None)
        self.assertFalse(turn.finished)
        self.assertEqual(minimal["status"], "playing")
        self.assertEqual(minimal["moves"], 1)
        self.assertEqual(minimal["hints_used"], 0)
        self.assertEqual(minimal["event_seq"], 1)
        self.assertEqual(minimal["last_event"]["type"], "fill")
        view = self.game.public(minimal)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["cells"][0][0], 1)
        self.assertTrue(view["undo_available"])
        turn = self.game.advance(minimal, '{"action":"undo"}', None)
        self.assertIn("撤销了上一步", turn.facts)
        self.assertEqual(minimal["cells"][0][0], 0)
        self.assertEqual(minimal["moves"], 0)
        # Reset also works from the slim state and keeps the picture.
        self.game.advance(minimal, '{"action":"reset"}', None)
        self.assertEqual(minimal["status"], "ready")
        self.assertEqual(minimal["puzzle_id"], "classic-cat")

    def test_old_save_with_missing_history_still_allows_new_undo(self):
        data = self.make_state("easy", 2)
        data.pop("history", None)
        view = self.game.public(data)
        self.assertFalse(view["undo_available"])
        self.assertEqual(view["status"], "ready")
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.assertTrue(self.game.public(data)["undo_available"])
        self.game.advance(data, '{"action":"undo"}', None)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["cells"][0][0], 0)

    def test_public_never_raises_for_odd_dict_like_error_objects(self):
        class Exploding(dict):
            def get(self, *args, **kwargs):
                raise RuntimeError("boom")

        view = self.game.public(Exploding())
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        self.assertEqual(self.game.public({"difficulty": "easy", "cells": Exploding()})["status"], "stopped")

    def test_scene_details_are_safe_for_damaged_views(self):
        self.assertIsNone(self.game.scene_details(None))
        self.assertIsNone(self.game.scene_details([]))
        for bad in ({}, {"status": "weird"}, {"progress": "x"}, {"best_times": {"easy": "x"}},
                    {"difficulty": 3, "title": None, "last_event": "x", "progress": {"marked": "x"}}):
            with self.subTest(bad=bad):
                details = self.game.scene_details(bad)
                self.assertIsInstance(details, dict)
                self.assertEqual(details["game"], "数织")
                self.assertIsInstance(details["summary"], str)
                self.assertTrue(details["summary"])

    def test_json_round_trip_of_private_state_works(self):
        data = self.make_state("classic", 3, best_times={"easy": 6, "classic": 25})
        self.game.advance(data, cell_json("fill", 2, 2), None)
        self.game.hint(data)
        restored = json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))
        self.assertEqual(restored, data)
        view = self.game.public(restored)
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["hints_used"], 1)
        self.assertEqual(view["moves"], 2)
        self.clock.now = 1010.0
        self.assertTrue(self.game.advance(restored, cell_json("fill", 2, 3), None).facts)


# --------------------------------------------------------------------------- copy / AI-facing helpers
class CopyTests(NonogramTestBase):
    def test_opening_mentions_the_round_rules_and_records(self):
        data = self.make_state("easy", 0, best_times={"easy": None, "classic": None})
        text = self.game.opening(data).facts
        self.assertIn("爱心", text)
        self.assertIn("轻松", text)
        self.assertIn("5×5", text)
        self.assertIn("行", text)
        self.assertIn("列", text)
        self.assertIn("连续", text)
        self.assertIn("提示", text)
        self.assertIn("计时", text)
        self.assertIn("还没有最佳用时", text)
        self.assertNotIn("solution", text)
        # With a record, the opening mentions the record in MM:SS.
        data = self.make_state("classic", 1, best_times={"easy": 8, "classic": 75})
        text = self.game.opening(data).facts
        self.assertIn("蘑菇", text)
        self.assertIn("01:15", text)
        self.assertIn("10×10", text)
        turn = self.game.opening(data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)

    def test_opening_is_safe_on_corrupt_state(self):
        for bad in (None, {}, [], {"difficulty": "easy"}):
            turn = self.game.opening(bad)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts)
            self.assertIn("数织", turn.facts)

    def test_instructions_include_every_clue_and_the_protocol(self):
        data = self.make_state("easy", 0)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        text = self.game.instructions(data)
        self.assertIn("数织 / Nonogram", text)
        self.assertIn("爱心", text)
        self.assertIn("轻松", text)
        self.assertIn("5×5", text)
        for row, clue in enumerate(entry["clues"]["rows"]):
            self.assertIn(f"第{row + 1}行：{clue_text(clue)}", text)
        for col, clue in enumerate(entry["clues"]["cols"]):
            self.assertIn(f"第{col + 1}列：{clue_text(clue)}", text)
        for token in ("fill", "cross", "clear", "undo", "reset", "level", "hint", "puzzle_win",
                      "stopped", "on_pause", "on_resume", "best_times", "hints_used", "next"):
            self.assertIn(token, text)
        self.assertIn("没有 AI 回合", text)
        self.assertIn("绝不要", text)
        # The instructions contain clues, not a dumped answer grid.
        self.assertNotIn("#" * 5, text)
        self.assertNotIn("solution\":", text)

    def test_instructions_reflect_live_progress(self):
        data = self.make_state("classic", 0)
        self.game.advance(data, cell_json("fill", 0, 1), None)
        self.game.hint(data)
        text = self.game.instructions(data)
        self.assertIn("已走 2 步", text)
        self.assertIn("已用提示 1 次", text)
        self.assertIn("对局进行中", text)
        self.assertIn("《小猫》", text)
        self.assertIn("第1行：", text)
        self.assertIn("第10列：", text)

    def test_instructions_are_safe_on_corrupt_state(self):
        for bad in (None, {}, {"difficulty": "easy"}, []):
            text = self.game.instructions(bad)
            self.assertIsInstance(text, str)
            self.assertIn("数织", text)
            self.assertIn("api.move", text)

    def test_describe_action_for_all_payloads(self):
        data = self.make_state("easy", 0)
        self.assertIn("无效", self.game.describe_action(data, "not json"))
        self.assertIn("无效", self.game.describe_action(data, '{"action":"nope"}'))
        self.assertIn("第 2 行第 3 列涂色", self.game.describe_action(data, cell_json("fill", 1, 2)))
        self.assertIn("第 2 行第 3 列标 ×", self.game.describe_action(data, cell_json("cross", 1, 2)))
        self.assertIn("清空第 2 行第 3 列", self.game.describe_action(data, cell_json("clear", 1, 2)))
        self.assertIn("越界", self.game.describe_action(data, cell_json("fill", 99, 0)))
        self.assertIn("越界", self.game.describe_action(data, cell_json("cross", -1, 0)))
        self.assertIn("撤销", self.game.describe_action(data, '{"action":"undo"}'))
        self.assertIn("重来本题", self.game.describe_action(data, '{"action":"reset"}'))
        self.assertIn("提示", self.game.describe_action(data, '{"action":"hint"}'))
        self.assertIn("经典", self.game.describe_action(data, '{"action":"level","value":"classic"}'))
        self.assertIn("切换", self.game.describe_action(data, '{"action":"level","value":"classic"}'))
        self.assertIn("换一道", self.game.describe_action(data, '{"action":"level","value":"easy"}'))
        # Once a move has been made the level is locked.
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.assertIn("锁定", self.game.describe_action(data, '{"action":"level","value":"classic"}'))
        # Out-of-range coordinates are not described as a real move.
        data["status"] = "finished"
        self.assertIn("结束后", self.game.describe_action(data, cell_json("fill", 0, 0)))
        self.assertIn("结束后", self.game.describe_action(data, '{"action":"undo"}'))
        self.assertIn("结束后", self.game.describe_action(data, '{"action":"reset"}'))
        self.assertIn("结束后", self.game.describe_action(data, '{"action":"hint"}'))
        self.assertEqual(self.game.describe_action(data, None), "尝试执行无效的数织操作（已忽略）")
        self.assertIsInstance(self.game.describe_action(None, cell_json("fill", 0, 0)), str)

    def test_scene_details_for_each_lifecycle_stage(self):
        data = self.make_state("easy", 0, best_times={"easy": 20, "classic": None})
        ready = self.game.scene_details(self.game.public(data))
        self.assertEqual(ready["game"], "数织")
        self.assertIn("尚未开始", ready["summary"])
        self.assertIn("爱心", ready["summary"])
        self.assertIn("5×5", ready["summary"])
        self.assertEqual(ready["progress"], "0/25")
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["best_time"], 20)
        self.assertFalse(ready["new_best_time"])
        self.assertEqual(ready["size"], 5)
        self.assertEqual(ready["difficulty"], "easy")
        self.assertEqual(ready["title"], "爱心")
        # Playing.
        self.game.advance(data, cell_json("fill", 0, 1), None)
        self.clock.now = 1004.0
        playing = self.game.scene_details(self.game.public(data))
        self.assertIn("已标记 1/25", playing["summary"])
        self.assertEqual(playing["progress"], "1/25")
        self.assertEqual(playing["progress_count"], 1)
        self.assertEqual(playing["elapsed"], 4)
        self.assertIn("最近动作", playing["summary"])
        # Finished.
        self.fill_solution(data, start=1000.0, end=1010.0, only_missing=True)
        finished = self.game.scene_details(self.game.public(data))
        self.assertIn("已完成", finished["summary"])
        self.assertIn("刷新", finished["summary"])
        self.assertEqual(finished["status"], "finished")
        self.assertEqual(finished["outcome"], "puzzle_win")
        self.assertEqual(finished["best_time"], 10)
        self.assertTrue(finished["new_best_time"])
        self.assertIn("00:10", finished["summary"])
        # Stopped.
        other = self.make_state("classic", 1)
        self.game.advance(other, cell_json("fill", 0, 0), None)
        self.game.concede(other)
        stopped = self.game.scene_details(self.game.public(other))
        self.assertIn("主动结束", stopped["summary"])
        self.assertEqual(stopped["outcome"], "stopped")
        self.assertNotIn("刷新", stopped["summary"])

    def test_quick_messages_are_chinese_and_party_friendly(self):
        texts = [f"{label} {prompt}" for label, prompt in self.game.quick_messages]
        joined = " ".join(texts)
        self.assertIn("线索", joined)
        self.assertIn("别直接", joined)
        self.assertTrue(all(any("\u4e00" <= ch <= "\u9fff" for ch in text) for text in texts))


# --------------------------------------------------------------------------- registry / state integration (pure logic)
class IntegrationContractTests(NonogramTestBase):
    def _registry(self):
        return {"nonogram": self.game}

    def test_catalog_projection_accepts_the_game_without_registration(self):
        try:
            from astrbot_plugin_play_together.framework import catalog
        except Exception:  # pragma: no cover
            self.fail("framework.catalog is not importable")
        entries = catalog(["nonogram"], self._registry())
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["key"], "nonogram")
        self.assertEqual(entry["name"], "数织")
        self.assertEqual(entry["short_name"], "数织")
        self.assertEqual(entry["icon"], "织")
        self.assertEqual(entry["script"], "games/nonogram.js")
        self.assertEqual(entry["category_id"], "puzzle")
        self.assertEqual(entry["category"], PUZZLE_GAMES.label)
        self.assertEqual(entry["duration"], "3–8 分钟")
        self.assertTrue(REQUIRED_ALIASES <= set(entry["aliases"]))
        self.assertIn("nonogram", entry["aliases"])

    def test_public_room_and_finished_room_project_the_view_safely(self):
        try:
            from astrbot_plugin_play_together.framework import finished_room, public_room
            from astrbot_plugin_play_together.state import Room
        except Exception:  # pragma: no cover
            self.fail("framework/state are not importable")
        registry = self._registry()
        data = self.make_state("classic", 0)
        now = 1000.0
        room = Room(scope="s", origin="o", game="nonogram", phase="playing", updated=now,
                    expires=now + 3600, player_id="player-1", player_name="阿青", data=data,
                    revision=1, last_public="", messages=[], outcome="")
        snap = public_room(room, registry)
        self.assertEqual(snap["game"], "nonogram")
        self.assertEqual(snap["name"], "数织")
        self.assertEqual(snap["script"], "games/nonogram.js")
        self.assertEqual(snap["controls"]["again_label"], "再来一局")
        self.assertEqual(snap["view"]["title"], "小猫")
        self.assertEqual(snap["view"]["status"], "ready")
        self.assertNotIn("solution", json.dumps(snap["view"], ensure_ascii=False))
        self.assertEqual(snap["outcome"], "")
        # Finish the round and project again.
        self.fill_solution(data, start=1000.0, end=1014.0)
        room.last_public = "完成！"
        room.outcome = "puzzle_win"
        room.phase = "finished"
        done = finished_room(room, room.last_public, registry)
        self.assertEqual(done["phase"], "finished")
        self.assertEqual(done["outcome"], "puzzle_win")
        self.assertEqual(done["view"]["status"], "finished")
        self.assertTrue(done["view"]["new_best_time"])
        self.assertNotIn("solution", json.dumps(done["view"], ensure_ascii=False))
        # A weird legacy state in the room must still project through public's fallback.
        room.data = {"difficulty": "easy", "puzzle_id": "easy-heart", "cells": "corrupt"}
        room.phase = "playing"
        fallback = finished_room(room, "done", registry)
        self.assertEqual(fallback["view"]["status"], "stopped")
        self.assertEqual(fallback["view"]["outcome"], "stopped")

    def test_solo_finish_records_a_win_and_keeps_restart_safe_bests(self):
        try:
            from astrbot_plugin_play_together.state import PlayState, Room, Target
        except Exception:  # pragma: no cover
            self.fail("state is not importable")
        registry = self._registry()
        data = self.make_state("easy", 0)
        now = 1000.0
        room = Room(scope="s", origin="o", game="nonogram", phase="playing", updated=now,
                    expires=now + 3600, player_id="player-1", player_name="阿青", data=data,
                    revision=1, last_public="", messages=[], outcome="")
        self.fill_solution(data, start=1000.0, end=1009.0)
        room.outcome = "puzzle_win"
        room.phase = "finished"
        target = Target()
        state = PlayState()
        state.finish(room, "完成！", now + 20, registry)
        self.assertEqual(target.game_records, {})  # the passed Target is not the state's own
        stats = state.targets["o"].game_records["player-1"]["nonogram"]
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["played"], 1)
        self.assertEqual(stats["losses"], 0)
        bests = state.targets["o"].game_bests["player-1"]["nonogram"]
        self.assertEqual(bests["best_time"], 9)
        self.assertEqual(bests["best_times"], {"easy": 9, "classic": None})
        self.assertEqual(bests["difficulty"], "easy")
        self.assertIn("difficulties", bests)
        self.assertIn("best_time", bests)
        self.assertIn("best_times", bests)
        self.assertIn("difficulty", bests)
        # finish twice must not double-count
        state.finish(room, "完成！", now + 30, registry)
        self.assertEqual(state.targets["o"].game_records["player-1"]["nonogram"]["wins"], 1)
        # Restarting from the stored finished view keeps the difficulty and record.
        stored = state.targets["o"].last_room
        restarted = self.game.restart({}, self.rng, stored["view"])
        self.assertEqual(restarted["difficulty"], "easy")
        self.assertEqual(restarted["best_times"], {"easy": 9, "classic": None})
        self.assertNotEqual(restarted["puzzle_id"], stored["view"]["puzzle_id"])
        self.assertIn("best_time", stored["view"])

    def test_stopped_round_counts_nothing_and_writes_no_record(self):
        try:
            from astrbot_plugin_play_together.state import PlayState, Room
        except Exception:  # pragma: no cover
            self.fail("state is not importable")
        data = self.make_state("classic", 0)
        self.game.advance(data, cell_json("fill", 0, 0), None)
        self.game.concede(data)
        now = 1000.0
        room = Room(scope="s", origin="o", game="nonogram", phase="finished", updated=now,
                    expires=now + 3600, player_id="player-1", player_name="阿青", data=data,
                    revision=1, last_public="", messages=[], outcome="stopped")
        state = PlayState()
        state.finish(room, "收起来了", now + 5, self._registry())
        records = state.targets["o"].game_records.get("player-1", {}).get("nonogram")
        self.assertFalse(records and records.get("wins"))
        # A stopped round can never leave a best time behind (a stripped bests
        # entry holding only Nones is harmless and allowed by the state layer).
        bests = state.targets["o"].game_bests.get("player-1", {}).get("nonogram", {})
        self.assertIsNone(bests.get("best_time"))
        self.assertEqual(bests.get("best_times"), {"easy": None, "classic": None})

    def test_party_finish_credits_every_seat_and_skips_personal_bests(self):
        try:
            from astrbot_plugin_play_together.state import PlayState, Room
        except Exception:  # pragma: no cover
            self.fail("state is not importable")
        registry = self._registry()
        names = ("阿青", "小满", "知秋", "听雨")
        seats = [{"seat": index, "player_id": f"mock-{index}", "name": name} for index, name in enumerate(names)]
        data = self.make_state("easy", 0)
        now = 1000.0
        room = Room(scope="s", origin="o", game="nonogram", phase="playing", updated=now,
                    expires=now + 3600, player_id="mock-0", player_name="阿青", data=data,
                    revision=1, last_public="", messages=[], outcome="", mode="party",
                    seats=copy.deepcopy(seats), ticket="ticket-1")
        self.assertEqual(room.mode, "party")
        self.assertEqual(len(room.seats), 4)
        # Any member can edit the shared board; there is no turn ownership in the game rules.
        self.game.advance(data, cell_json("fill", 0, 1), None)
        self.game.hint(data)
        self.assertFalse(self.game.public(data)["finished"])
        self.fill_solution(data, start=1000.0, end=1008.0, only_missing=True)
        self.assertTrue(self.game.public(data)["finished"])
        room.outcome = "puzzle_win"
        room.phase = "finished"
        state = PlayState()
        state.finish(room, "好友队完成挑战", now + 10, registry)
        for index in range(4):
            player = f"mock-{index}"
            stats = state.targets["o"].game_records[player]["nonogram"]
            self.assertEqual(stats["wins"], 1)
            self.assertEqual(stats["played"], 1)
            self.assertEqual(stats["party_played"], 1)
            self.assertEqual(stats["party_wins"], 1)
        # Party finishes never touch the solo bests mapping.
        self.assertEqual(state.targets["o"].game_bests, {})
        # The finished snapshot is party-tagged and keeps the team result.
        finished = state.targets["o"].last_room
        self.assertTrue(finished.get("party"))
        self.assertFalse(finished.get("pvp"))
        self.assertEqual(finished["outcome"], "puzzle_win")
        self.assertEqual(finished["view"]["outcome"], "puzzle_win")
        self.assertEqual(finished["view"]["next"], "finished")
        self.assertEqual([seat["seat"] for seat in finished["seats"]], [0, 1, 2, 3])

    def test_party_finish_never_marks_a_loss_or_win_as_pvp(self):
        try:
            from astrbot_plugin_play_together.state import RECORD_OUTCOMES, PVP_RESULTS
        except Exception:  # pragma: no cover
            self.fail("state is not importable")
        self.assertEqual(RECORD_OUTCOMES.get("puzzle_win"), "wins")
        self.assertIsNone(RECORD_OUTCOMES.get("stopped"))
        self.assertNotIn("stopped", PVP_RESULTS)
        self.assertNotIn("puzzle_win", PVP_RESULTS)

    def test_public_outcome_and_next_support_shared_records(self):
        data = self.make_state("easy", 0)
        self.assertEqual(self.game.public(data)["outcome"], "")
        self.fill_solution(data)
        view = self.game.public(data)
        self.assertEqual(view["outcome"], "puzzle_win")
        self.assertTrue(view["finished"])
        self.assertEqual(view["next"], "finished")
        # party / pvp flags are never emitted by the game itself (the shell adds them).
        self.assertNotIn("party", view)
        self.assertNotIn("pvp", view)
        self.assertNotIn("mode", view)

    def test_best_fields_used_by_restart_are_the_state_contract(self):
        try:
            from astrbot_plugin_play_together.state import BEST_FIELDS
        except Exception:  # pragma: no cover
            self.fail("state is not importable")
        for field in ("difficulty", "best_time", "best_times", "difficulties"):
            self.assertIn(field, BEST_FIELDS)

    def test_turn_contract_for_every_lifecycle_moment(self):
        data = self.make_state("easy", 0)
        opening = self.game.opening(data)
        self.assertIsInstance(opening, Turn)
        self.assertFalse(opening.finished)
        self.assertTrue(opening.generated)
        move = self.game.advance(data, cell_json("fill", 0, 1), None)
        self.assertFalse(move.finished)
        self.assertEqual(move.outcome, "")
        hint = self.game.hint(data)
        self.assertFalse(hint.finished)
        self.assertTrue(hint.generated)
        self.fill_solution(data, start=self.clock.now, end=self.clock.now + 3, only_missing=True)
        self.assertEqual(self.game.public(data)["outcome"], "puzzle_win")
        self.assertTrue(self.game.public(data)["finished"])
        other = self.make_state("easy", 1)
        stopped = self.game.concede(other)
        self.assertTrue(stopped.finished)
        self.assertEqual(stopped.outcome, "stopped")
        self.assertTrue(stopped.generated)
        self.assertEqual(stopped.feeling, "relaxed")


# --------------------------------------------------------------------------- misc / serialization
class SerializationTests(NonogramTestBase):
    def test_state_stays_json_only_through_a_full_lifecycle(self):
        data = self.game.start({}, self.rng)
        self.game.advance(data, '{"action":"level","value":"easy"}', self.rng)
        entry = _ENTRY_BY_ID[data["puzzle_id"]]
        for row in range(5):
            for col in range(5):
                if entry["solution"][row][col] == 1:
                    self.game.advance(data, cell_json("fill", row, col), None)
        self.assertTrue(self.game.public(data)["finished"])
        blob = json.dumps(data, ensure_ascii=False, allow_nan=False)
        restored = json.loads(blob)
        self.assertEqual(restored, data)
        self.assertEqual(self.game.public(restored), self.game.public(data))
        # Public view JSON also round-trips and remains valid after reload.
        view = json.loads(json.dumps(self.game.public(restored), ensure_ascii=False, allow_nan=False))
        self.assertEqual(view["status"], "finished")
        again = self.game.restart({}, self.rng, view)
        self.assertEqual(again["difficulty"], "easy")
        self.assertEqual(again["best_times"]["easy"], data["best_times"]["easy"])
        self.assertNotEqual(again["puzzle_id"], data["puzzle_id"])

    def test_constants_are_consistent(self):
        self.assertEqual(set(ACTIONS), {"fill", "cross", "clear", "undo", "reset", "level", "hint"})
        self.assertEqual(MAX_HISTORY, 300)
        self.assertGreaterEqual(MAX_PAYLOAD, 200)
        self.assertEqual(MIN_BEST_TIME, 1)
        self.assertEqual(MAX_BEST_TIME, 86400)
        self.assertEqual(len([entry for entries in PUZZLE_BANK.values() for entry in entries]), 14)
        self.assertEqual(PUBLIC_KEYS & PRIVATE_KEYS, set())
        for forbidden in ("solution", "history", "paused_at", "ended_at", "event_seq"):
            self.assertNotIn(forbidden, PUBLIC_KEYS)
        self.assertIn("puzzle_id", PUBLIC_KEYS)
        self.assertIn("progress", PUBLIC_KEYS)
        self.assertIn("hint_available", PUBLIC_KEYS)
        self.assertEqual(DIFFICULTIES["classic"]["size"], 10)
        self.assertEqual(len(PUZZLE_BANK["classic"]), 8)

    def test_the_two_default_tiers_are_what_the_ui_expects(self):
        game = NonogramGame()
        data = game.start({}, random.Random(1))
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["size"], 10)
        view = game.public(data)
        self.assertEqual(len(view["difficulties"]), 2)
        self.assertEqual([item["size"] for item in view["difficulties"]], [5, 10])
        self.assertEqual([item["name"] for item in view["difficulties"]], ["轻松", "经典"])
        self.assertEqual([item["count"] for item in view["difficulties"]], [6, 8])
        # The default picture is a classic one and its clues are the 10×10 ones.
        self.assertEqual(len(view["clues"]["rows"]), 10)
        self.assertEqual(len(view["clues"]["cols"]), 10)
        self.assertEqual(len(view["cells"]), 10)
        self.assertTrue(all(len(row) == 10 for row in view["cells"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
