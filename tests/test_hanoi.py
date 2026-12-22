"""Rules, levels, undo/reset, BFS hints, pause hooks, bests and copy for 汉诺塔."""

import copy
import itertools
import json
import random
import sys
import unittest
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.game_api import PUZZLE_GAMES, Game, Turn
from astrbot_plugin_play_together.hanoi import (
    DEFAULT_DIFFICULTY,
    DIFFICULTIES,
    DIFFICULTY_IDS,
    DIFFICULTY_ORDER,
    GOAL_PEG,
    MAX_BEST_MOVES,
    MAX_BEST_TIME,
    MIN_BEST_MOVES,
    MIN_BEST_TIME,
    PEG_COUNT,
    PEG_NAMES,
    START_PEG,
    STATUSES,
    UNDO_LIMIT,
    HanoiGame,
    difficulty_name,
    discs_for,
    distance_to_goal,
    goal_pegs,
    initial_pegs,
    min_moves_for,
    min_moves_for_discs,
    optimal_moves,
    parse_command,
    resolve_difficulty,
)

REQUIRED_ALIASES = {"hanoi", "tower of hanoi", "汉诺塔", "河内塔"}
ICONS_ALREADY_USED_BY_OTHER_GAMES = {
    "◉", "四", "☰", "☯", "✦", "#", "✎", "▤", "◈", "兽", "连", "❖", "⊞",
    "✹", "◐", "▦", "▣", "⊡", "✧", "÷", "接", "图", "帥",
}
PUBLIC_KEYS = {
    "discs", "difficulty", "difficulty_name", "difficulties", "pegs", "peg_names", "moves",
    "min_moves", "elapsed", "started_at", "status", "finished", "outcome", "best_moves",
    "best_time", "best_moves_all", "best_times", "hint", "undo_available", "last_move",
    "last_event", "progress", "settled", "new_best", "new_best_moves", "new_best_time",
}
DIFFICULTY_KEYS = {"id", "name", "discs", "best_moves", "best_time"}
HINT_KEYS = {"from", "to", "from_name", "to_name", "disc", "kind", "text"}
PRIVATE_KEYS = {
    "history", "hint_count", "event_seq", "paused_at", "ended_at", "solution", "path",
    "distances", "rng", "random", "seed", "last_event_raw", "best_times_all",
}
NO_RECORDS = {"easy": None, "classic": None, "expert": None}
LEVEL_DISCS = {"easy": 3, "classic": 4, "expert": 5}
LEVEL_NAMES = {"easy": "轻松", "classic": "经典", "expert": "挑战"}
LEVEL_MIN = {"easy": 7, "classic": 15, "expert": 31}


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


class BoomRng:
    """Any access to randomness fails: Tower of Hanoi must be deterministic."""

    def __getattr__(self, name):
        raise AssertionError(f"the rules must never touch rng.{name}")


def move_json(source, target, *, action=True):
    payload = {"from": source, "to": target}
    if action:
        payload = {"action": "move", **payload}
    return json.dumps(payload, ensure_ascii=False)


def optimal_sequence(discs, source=START_PEG, target=GOAL_PEG, spare=1):
    """Classic recursive shortest solution as a list of ``(from, to)`` tuples."""
    if discs == 0:
        return []
    return (optimal_sequence(discs - 1, source, spare, target)
            + [(source, target)]
            + optimal_sequence(discs - 1, spare, target, source))


_ORACLES = {}


def oracle_distances(discs):
    """Independent BFS oracle written only in this test file."""
    if discs not in _ORACLES:
        start = ((), (), tuple(range(discs, 0, -1)))
        distances = {start: 0}
        queue = deque([start])
        while queue:
            state = queue.popleft()
            for source in range(PEG_COUNT):
                if not state[source]:
                    continue
                disc = state[source][-1]
                for target in range(PEG_COUNT):
                    if target == source:
                        continue
                    if state[target] and state[target][-1] < disc:
                        continue
                    nxt = [list(peg) for peg in state]
                    nxt[target].append(nxt[source].pop())
                    nxt = tuple(tuple(peg) for peg in nxt)
                    if nxt not in distances:
                        distances[nxt] = distances[state] + 1
                        queue.append(nxt)
        _ORACLES[discs] = distances
    return _ORACLES[discs]


def oracle_distance(pegs, discs):
    state = tuple(tuple(peg) for peg in pegs)
    return oracle_distances(discs).get(state)


def legal_moves_for(pegs):
    """Every legal ``(from, to)`` pair for *pegs* (test-side reference)."""
    result = []
    for source in range(PEG_COUNT):
        if not pegs[source]:
            continue
        disc = pegs[source][-1]
        for target in range(PEG_COUNT):
            if target == source:
                continue
            if not pegs[target] or pegs[target][-1] > disc:
                result.append((source, target))
    return result


def apply_move(pegs, source, target):
    nxt = [list(peg) for peg in pegs]
    nxt[target].append(nxt[source].pop())
    return nxt


def all_configurations(discs):
    """Yield all 3**N legal layouts (every disc assigned to one of 3 pegs)."""
    for assignment in itertools.product(range(PEG_COUNT), repeat=discs):
        pegs = [[], [], []]
        for disc in range(discs, 0, -1):
            pegs[assignment[disc - 1]].append(disc)
        yield pegs


def random_walk(discs, steps, rng):
    pegs = initial_pegs(discs)
    for _ in range(steps):
        candidates = legal_moves_for(pegs)
        source, target = rng.choice(candidates)
        pegs[target].append(pegs[source].pop())
    return pegs


def snapshot(data):
    return copy.deepcopy(data)


def make_game(difficulty="classic", now=1000.0):
    """A fresh game, clock and level-ready state (default classic, 4 discs)."""
    clock = FakeClock(now)
    game = HanoiGame(clock)
    data = game.start({}, BoomRng())
    if difficulty != DEFAULT_DIFFICULTY:
        game.advance(data, json.dumps({"action": "level", "value": difficulty}), BoomRng())
    return game, clock, data


def play_win(game, data, difficulty, clock, elapsed=0.0, wasted=0):
    """Play a shortest win (optionally after legal A<->B bounces) in *elapsed* s.

    The clock is pinned at its current value for every move except the last,
    which lands at ``start + elapsed``; this makes the recorded time exact.
    """
    start = clock.now
    pairs = []
    for _ in range(wasted // 2):
        pairs.extend([(0, 1), (1, 0)])
    pairs.extend(optimal_sequence(LEVEL_DISCS[difficulty]))
    last = len(pairs) - 1
    turn = None
    for index, (source, target) in enumerate(pairs):
        if index == last:
            clock.now = start + elapsed
        turn = game.advance(data, move_json(source, target), BoomRng())
    return turn, len(pairs)


class HanoiTestBase(unittest.TestCase):
    """Common fixtures; every game instance gets the deterministic clock."""

    def setUp(self):
        self.clock = FakeClock(1000.0)
        self.game = HanoiGame(self.clock)
        self.rng = BoomRng()
        self.data = self.game.start({}, self.rng)

    def view(self, data=None):
        return self.game.public(self.data if data is None else data)

    def advance(self, text, data=None):
        return self.game.advance(self.data if data is None else data, text, self.rng)

    def move(self, source, target, data=None):
        return self.advance(move_json(source, target), data)

    def data_for(self, difficulty="classic", pegs=None, **fields):
        """A fresh state for *difficulty* (optionally with a forced layout)."""
        data = self.game.start({}, self.rng)
        if difficulty != DEFAULT_DIFFICULTY:
            self.game.advance(data, json.dumps({"action": "level", "value": difficulty}), self.rng)
        if pegs is not None:
            self.assertEqual(sorted(d for peg in pegs for d in peg),
                             list(range(1, LEVEL_DISCS[difficulty] + 1)))
            data["pegs"] = [list(peg) for peg in pegs]
        data.update(fields)
        return data

    def play(self, data, pairs):
        turn = None
        for source, target in pairs:
            turn = self.game.advance(data, move_json(source, target), self.rng)
        return turn

    def win(self, data, difficulty, elapsed=0.0, wasted=0):
        """Play a known shortest win, optionally with legal wasted bounces first."""
        return play_win(self.game, data, difficulty, self.clock, elapsed, wasted)


# --------------------------------------------------------------------------- metadata
class MetadataTests(unittest.TestCase):
    def test_is_game_subclass(self):
        self.assertTrue(issubclass(HanoiGame, Game))
        self.assertIsInstance(HanoiGame(), Game)

    def test_name_aliases_category_script_duration(self):
        self.assertEqual(HanoiGame.name, "汉诺塔")
        self.assertEqual(HanoiGame.category, PUZZLE_GAMES)
        self.assertEqual(HanoiGame.web_script, "games/hanoi.js")
        self.assertEqual(HanoiGame.duration, "1–5 分钟")
        terms = {item.casefold() for item in
                 (HanoiGame.name, HanoiGame.short_name, *HanoiGame.aliases)}
        for alias in REQUIRED_ALIASES:
            self.assertIn(alias, terms)
        self.assertEqual(len(HanoiGame.aliases), len(set(HanoiGame.aliases)))
        self.assertTrue(all(isinstance(item, str) and item.strip() for item in HanoiGame.aliases))

    def test_icon_is_single_unused_character(self):
        icon = HanoiGame.icon
        self.assertIsInstance(icon, str)
        self.assertEqual(len(icon), 1)
        self.assertEqual(icon.strip(), icon)
        self.assertNotIn(icon, ICONS_ALREADY_USED_BY_OTHER_GAMES)

    def test_difficulty_table_and_minimum_moves(self):
        self.assertEqual(tuple(DIFFICULTY_IDS), ("easy", "classic", "expert"))
        self.assertEqual(DIFFICULTY_ORDER, DIFFICULTY_IDS)
        self.assertEqual(DEFAULT_DIFFICULTY, "classic")
        self.assertEqual(set(DIFFICULTIES), set(LEVEL_DISCS))
        for key in DIFFICULTY_IDS:
            spec = DIFFICULTIES[key]
            self.assertEqual(spec["id"], key)
            self.assertEqual(spec["name"], LEVEL_NAMES[key])
            self.assertEqual(spec["discs"], LEVEL_DISCS[key])
            self.assertEqual(min_moves_for(key), LEVEL_MIN[key])
            self.assertEqual(discs_for(key), LEVEL_DISCS[key])
            self.assertEqual(difficulty_name(key), LEVEL_NAMES[key])
        self.assertEqual([min_moves_for_discs(n) for n in (3, 4, 5)], [7, 15, 31])
        self.assertEqual(initial_pegs(3), [[3, 2, 1], [], []])
        self.assertEqual(goal_pegs(3), [[], [], [3, 2, 1]])
        self.assertEqual(goal_pegs(5), [[], [], [5, 4, 3, 2, 1]])
        self.assertEqual(PEG_NAMES, ("A", "B", "C"))

    def test_helpers_fall_back_safely(self):
        self.assertEqual(resolve_difficulty("easy"), "easy")
        self.assertEqual(resolve_difficulty("expert"), "expert")
        for bad in ("hard", "", None, 3, ["easy"], {"id": "easy"}):
            self.assertEqual(resolve_difficulty(bad), "classic")
        self.assertEqual(discs_for("expert"), 5)
        for bad in ("nope", None, 4):
            self.assertEqual(discs_for(bad), 4)
            self.assertEqual(difficulty_name(bad), "经典")
        self.assertEqual(difficulty_name("easy"), "轻松")
        self.assertEqual(min_moves_for("nope"), 15)

    def test_controls_and_roles(self):
        controls = HanoiGame().controls({})
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertEqual(controls["concede_label"], "结束本局")
        self.assertEqual(set(HanoiGame.player_roles), {"human", "ai"})
        self.assertTrue(all(isinstance(value, str) and value.strip()
                            for value in HanoiGame.player_roles.values()))

    def test_quick_messages_are_complete(self):
        messages = HanoiGame.quick_messages
        self.assertGreaterEqual(len(messages), 4)
        seen = set()
        for item in messages:
            self.assertIsInstance(item, tuple)
            self.assertEqual(len(item), 2)
            label, text = item
            self.assertTrue(isinstance(label, str) and label.strip())
            self.assertTrue(isinstance(text, str) and len(text.strip()) >= 10)
            self.assertNotIn(label, seen)
            seen.add(label)
        self.assertTrue(any("汉诺塔" in text for _, text in messages))


# --------------------------------------------------------------------------- initial state
class InitialStateTests(HanoiTestBase):
    def test_start_defaults_to_classic_four_discs(self):
        data = self.data
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["discs"], 4)
        self.assertEqual(data["pegs"], [[4, 3, 2, 1], [], []])
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["history"], [])
        self.assertEqual(data["status"], "ready")
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["ended_at"])
        self.assertIsNone(data["paused_at"])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["hint_count"], 0)
        self.assertEqual(data["event_seq"], 0)
        self.assertEqual(data["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(data["best_moves"], NO_RECORDS)
        self.assertEqual(data["best_times"], NO_RECORDS)
        self.assertFalse(data["new_best"])
        self.assertFalse(data["new_best_moves"])
        self.assertFalse(data["new_best_time"])

    def test_start_ignores_config_and_rng(self):
        game = HanoiGame(FakeClock())
        data = game.start({"hanoi_difficulty": "expert", "difficulty": "easy"}, BoomRng())
        self.assertEqual(data["difficulty"], "classic")
        self.assertEqual(data["discs"], 4)
        self.assertEqual(data["pegs"], [[4, 3, 2, 1], [], []])

    def test_each_level_initial_board(self):
        for difficulty in DIFFICULTY_IDS:
            with self.subTest(difficulty=difficulty):
                data = self.data_for(difficulty)
                discs = LEVEL_DISCS[difficulty]
                self.assertEqual(self.view(data)["discs"], discs)
                self.assertEqual(self.view(data)["pegs"], [list(range(discs, 0, -1)), [], []])
                self.assertEqual(self.view(data)["min_moves"], LEVEL_MIN[difficulty])
                self.assertEqual(self.view(data)["progress"], 0)
                self.assertEqual(self.view(data)["settled"], 0)

    def test_initial_public_contract(self):
        view = self.view()
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertEqual(view["difficulty"], "classic")
        self.assertEqual(view["difficulty_name"], "经典")
        self.assertEqual(view["discs"], 4)
        self.assertEqual(view["pegs"], [[4, 3, 2, 1], [], []])
        self.assertEqual(view["peg_names"], ["A", "B", "C"])
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["min_moves"], 15)
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["started_at"])
        self.assertEqual(view["status"], "ready")
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")
        self.assertIsNone(view["best_moves"])
        self.assertIsNone(view["best_time"])
        self.assertEqual(view["best_moves_all"], NO_RECORDS)
        self.assertEqual(view["best_times"], NO_RECORDS)
        self.assertIsNone(view["hint"])
        self.assertIs(view["undo_available"], False)
        self.assertIsNone(view["last_move"])
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(view["progress"], 0)
        self.assertEqual(view["settled"], 0)
        self.assertIs(view["new_best"], False)
        self.assertIs(view["new_best_moves"], False)
        self.assertIs(view["new_best_time"], False)
        expected = [
            {"id": key, "name": LEVEL_NAMES[key], "discs": LEVEL_DISCS[key],
             "best_moves": None, "best_time": None}
            for key in DIFFICULTY_IDS
        ]
        self.assertEqual(view["difficulties"], expected)
        for entry in view["difficulties"]:
            self.assertEqual(set(entry), DIFFICULTY_KEYS)

    def test_initial_state_is_plain_json(self):
        text = json.dumps(self.data, ensure_ascii=False, allow_nan=False)
        self.assertEqual(json.loads(text), self.data)
        view_text = json.dumps(self.view(), ensure_ascii=False, allow_nan=False)
        self.assertEqual(json.loads(view_text), self.view())

    def test_public_does_not_expose_private_state(self):
        view = self.view()
        self.assertFalse(PUBLIC_KEYS & PRIVATE_KEYS)
        for key in PRIVATE_KEYS:
            self.assertNotIn(key, view)


# --------------------------------------------------------------------------- parser
class ParseCommandTests(unittest.TestCase):
    def test_valid_commands(self):
        cases = [
            ('{"action":"move","from":0,"to":2}', ("move", (0, 2))),
            ('{"from":2,"to":0}', ("move", (2, 0))),
            ('  {"action":"move","from":1,"to":0}  ', ("move", (1, 0))),
            ('{"to":1,"from":2,"action":"move"}', ("move", (2, 1))),
            ('{"action":"undo"}', ("undo", None)),
            ('{"action":"reset"}', ("reset", None)),
            ('{"action":"level","value":"easy"}', ("level", "easy")),
            ('{"action":"level","value":"classic"}', ("level", "classic")),
            ('{"action":"level","value":"expert"}', ("level", "expert")),
            ({"action": "move", "from": 1, "to": 2}, ("move", (1, 2))),
            ({"from": 0, "to": 1}, ("move", (0, 1))),
            ({"action": "undo"}, ("undo", None)),
            ({"action": "level", "value": "easy"}, ("level", "easy")),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(parse_command(payload), expected)

    def test_invalid_commands(self):
        invalid = [
            "", "   ", "{}", "[]", "null", "true", "123", "1.5", '"move"', "{",
            '{"from":0,"to":2', "from=0&to=2", "undefined",
            '{"action":"move","from":0}', '{"action":"move","to":2}',
            '{"from":0}', '{"to":2}', '{"action":"move","from":0,"to":2,"extra":1}',
            '{"from":0,"to":2,"extra":1}',
            '{"action":"move","from":0,"to":2,"type":"move"}',
            '{"type":"move","from":0,"to":2}', '{"op":"move","from":0,"to":2}',
            '{"action":"move","action":"undo","from":0,"to":2}',
            '{"from":0,"from":1,"to":2}',
            '{"action":"undo","from":0,"to":2}', '{"action":"reset","value":"easy"}',
            '{"action":"undo","x":0}', '{"action":"level"}',
            '{"action":"level","value":3}', '{"action":"level","value":"hard"}',
            '{"action":"level","value":true}', '{"action":"level","value":"easy","extra":0}',
            '{"action":"level","value":"easy","action":"reset"}',
            '{"action":"hint"}', '{"action":"concede"}', '{"action":"undo","action":"reset"}',
            '{"action":"move","from":-1,"to":2}', '{"action":"move","from":0,"to":3}',
            '{"action":"move","from":99,"to":0}', '{"action":"move","from":0,"to":-1}',
            '{"action":"move","from":0.0,"to":2}', '{"action":"move","from":0,"to":2.0}',
            '{"action":"move","from":true,"to":2}', '{"action":"move","from":0,"to":false}',
            '{"action":"move","from":"0","to":2}', '{"action":"move","from":0,"to":"2"}',
            '{"action":"move","from":null,"to":2}', '{"action":"move","from":[0],"to":2}',
            '{"action":"move","from":{},"to":2}', '{"action":"move","from":0,"to":1e0}',
            '{"action":"move","from":0,"to":999999999999999999999999}',
            '{"action":"move","from":0,"to":2,"action":true}',
            '{"action":null,"from":0,"to":2}',
            '{"action":["move"],"from":0,"to":2}',
            "[" * 120 + "]" * 120,
            '{"a":"' + "x" * 300 + '"}',
            None, 0, 2, True, False, 1.5, [], [0, 2], b"{}",
        ]
        for payload in invalid:
            with self.subTest(payload=repr(payload)[:80]):
                self.assertIsNone(parse_command(payload))

    def test_parse_command_does_not_raise_on_hostile_objects(self):
        class Hostile(dict):
            def get(self, *args, **kwargs):
                raise RuntimeError("boom")

        for payload in (Hostile(), "{" * 5000, '{"action":"level","value":"easy"}' + " " * 500):
            with self.subTest(payload=type(payload).__name__):
                try:
                    parse_command(payload)
                except Exception as error:  # noqa: BLE001 - the parser must be total
                    self.fail(f"parse_command raised {error!r}")


# --------------------------------------------------------------------------- moves
class MoveTests(HanoiTestBase):
    def test_legal_move_moves_top_disc_and_starts_clock(self):
        turn = self.move(0, 2)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertIn("1 号盘", turn.facts)
        self.assertIn("计时开始", turn.facts)
        data = self.data
        self.assertEqual(data["pegs"], [[4, 3, 2], [], [1]])
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(data["ended_at"])
        self.assertEqual(data["started_at"], 1000.0)
        self.assertEqual(data["history"], [{
            "pegs": [[4, 3, 2, 1], [], []], "moves": 0,
            "move": {"from": 0, "to": 2, "disc": 1},
        }])
        self.assertEqual(data["last_event"],
                         {"seq": 1, "type": "move", "from": 0, "to": 2, "disc": 1})
        view = self.view()
        self.assertEqual(view["status"], "playing")
        self.assertEqual(view["moves"], 1)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["started_at"], 1000.0)
        self.assertEqual(view["last_move"], {"type": "move", "from": 0, "to": 2, "disc": 1})
        self.assertEqual(view["progress"], 1)
        self.assertEqual(view["settled"], 0)
        self.assertIs(view["undo_available"], True)

    def test_move_accepts_action_and_top_level_forms(self):
        from_action = self.move(0, 2)
        top_level = self.game.advance(self.data, '{"from":0,"to":1}', self.rng)
        self.assertFalse(from_action.finished)
        self.assertFalse(top_level.finished)
        self.assertEqual(self.data["pegs"], [[4, 3], [2], [1]])
        self.assertEqual(self.data["moves"], 2)
        self.assertEqual(self.data["last_event"]["disc"], 2)
        self.assertEqual(self.data["last_event"]["to"], 1)

    def test_move_accepts_plain_dict_payload(self):
        turn = self.game.advance(self.data, {"from": 0, "to": 2}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["pegs"], [[4, 3, 2], [], [1]])
        turn = self.game.advance(self.data, {"action": "move", "from": 0, "to": 1}, self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["pegs"], [[4, 3], [2], [1]])

    def test_only_top_disc_is_moved(self):
        self.move(0, 2)  # 1 -> C
        self.move(0, 1)  # 2 -> B, not the 1 resting on C
        self.assertEqual(self.data["pegs"], [[4, 3], [2], [1]])
        self.assertEqual(self.data["moves"], 2)
        self.assertEqual(self.data["last_event"]["disc"], 2)

    def test_same_peg_is_rejected(self):
        before = snapshot(self.data)
        turn = self.advance(move_json(0, 0))
        self.assertFalse(turn.finished)
        self.assertIn("同一根", turn.facts)
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["status"], "ready")
        self.assertIsNone(self.data["started_at"])

    def test_empty_source_is_rejected(self):
        before = snapshot(self.data)
        turn = self.advance(move_json(1, 2))
        self.assertIn("空", turn.facts)
        self.assertEqual(self.data, before)
        turn = self.advance('{"from":2,"to":0}')
        self.assertIn("空", turn.facts)
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["event_seq"], 0)

    def test_big_on_small_is_rejected(self):
        self.move(0, 2)  # 1 on C
        before = snapshot(self.data)
        turn = self.advance(move_json(0, 2))  # 2 is bigger than the 1 on C
        self.assertFalse(turn.finished)
        self.assertIn("大", turn.facts)
        self.assertIn("小", turn.facts)
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.data["pegs"], [[4, 3, 2], [], [1]])

    def test_out_of_range_pegs_are_rejected(self):
        before = snapshot(self.data)
        for payload in ('{"action":"move","from":-1,"to":2}', '{"action":"move","from":0,"to":3}',
                        '{"from":3,"to":0}', '{"from":0,"to":-9}', '{"from":99,"to":98}'):
            with self.subTest(payload=payload):
                turn = self.game.advance(self.data, payload, self.rng)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertIn("没有生效", turn.facts)
                self.assertEqual(self.data, before)
        self.assertEqual(self.data["status"], "ready")

    def test_non_integer_pegs_are_rejected(self):
        before = snapshot(self.data)
        payloads = [
            {"action": "move", "from": True, "to": 2},
            {"action": "move", "from": 0, "to": False},
            {"action": "move", "from": 0.0, "to": 2},
            {"action": "move", "from": 0, "to": 2.0},
            {"action": "move", "from": "0", "to": 2},
            {"action": "move", "from": 0, "to": None},
            {"action": "move", "from": [0], "to": 2},
            {"action": "move", "from": 0, "to": {"peg": 2}},
            '{"action":"move","from":0,"to":1e0}',
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                turn = self.game.advance(self.data, payload, self.rng)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertEqual(self.data, before)

    def test_extra_fields_are_rejected(self):
        before = snapshot(self.data)
        payloads = [
            '{"action":"move","from":0,"to":2,"extra":true}',
            '{"from":0,"to":2,"extra":1}',
            '{"action":"move","from":0,"to":2,"disc":1}',
            '{"action":"move","from":0,"to":2,"value":"easy"}',
            '{"action":"undo","from":0,"to":2}',
            '{"action":"undo","value":"x"}',
            '{"action":"reset","value":"easy"}',
            '{"action":"level","value":"easy","extra":1}',
            '{"action":"level","value":"easy","from":0,"to":2}',
            '{"action":"move","from":0,"to":2,"action":"reset"}',
            '{"from":0,"from":1,"to":2}',
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                turn = self.game.advance(self.data, payload, self.rng)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertEqual(self.data, before)

    def test_conflicting_type_or_op_fields_are_rejected(self):
        before = snapshot(self.data)
        for payload in (
            {"action": "move", "type": "undo", "from": 0, "to": 2},
            {"type": "move", "from": 0, "to": 2},
            {"op": "move", "from": 0, "to": 2},
            {"action": "level", "op": "reset", "value": "easy"},
            {"action": "move", "op": "move", "from": 0, "to": 2},
        ):
            with self.subTest(payload=payload):
                turn = self.game.advance(self.data, payload, self.rng)
                self.assertFalse(turn.finished)
                self.assertEqual(self.data, before)

    def test_unknown_and_malformed_actions_are_rejected(self):
        before = snapshot(self.data)
        payloads = [
            '{"action":"jump","from":0,"to":2}', '{"action":"hint"}',
            '{"action":"concede"}', '{"action":"undo ","x":1}', "{}", "[]", "null",
            "{", "not json", "123", '"move"', " ",
            '{"action":"move","from":0}', '{"action":"move","to":2}',
            '{"action":"level"}', '{"action":"level","value":"nightmare"}',
            '{"action":"level","value":1}', '{"action":"level","value":null}',
            '{"action":"reset","action":"undo"}',
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                turn = self.game.advance(self.data, payload, self.rng)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertEqual(self.data, before)

    def test_illegal_attempts_never_start_clock_or_count(self):
        before = snapshot(self.data)
        attempts = [move_json(0, 0), move_json(1, 2), "{", '{"action":"level","value":"nightmare"}']
        for payload in attempts:
            self.game.advance(self.data, payload, self.rng)
        self.assertEqual(self.data, before)
        view = self.view()
        self.assertEqual(view["status"], "ready")
        self.assertIsNone(view["started_at"])
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["moves"], 0)
        self.assertEqual(self.data["event_seq"], 0)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertIs(view["undo_available"], False)
        self.assertIsNone(view["hint"])
        self.assertEqual(self.data["history"], [])
        # A first legal move afterwards still works and starts the timer at "now".
        self.clock.now = 1234.5
        turn = self.move(0, 2)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["started_at"], 1234.5)
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.data["status"], "playing")

    def test_each_level_accepts_a_first_legal_move(self):
        for difficulty in DIFFICULTY_IDS:
            with self.subTest(difficulty=difficulty):
                data = self.data_for(difficulty)
                turn = self.game.advance(data, move_json(0, 1), self.rng)
                self.assertFalse(turn.finished)
                discs = LEVEL_DISCS[difficulty]
                self.assertEqual(data["pegs"], [list(range(discs, 1, -1)), [1], []])
                self.assertEqual(data["moves"], 1)
                self.assertEqual(data["status"], "playing")
                self.assertEqual(self.game.public(data)["last_event"]["disc"], 1)

    def test_large_payload_and_duplicate_keys_are_rejected(self):
        before = snapshot(self.data)
        huge = '{"action":"move","from":0,"to":2,"pad":"' + "x" * 500 + '"}'
        for payload in (huge, "[" * 150 + "]" * 150):
            turn = self.game.advance(self.data, payload, self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(self.data, before)

    def test_legal_move_after_rejected_attempts_clears_hint(self):
        self.game.hint(self.data)
        self.assertIsNotNone(self.view()["hint"])
        rejected = self.move(0, 0)
        self.assertFalse(rejected.finished)
        self.assertIsNotNone(self.view()["hint"])
        rejected = self.move(1, 2)
        self.assertFalse(rejected.finished)
        self.assertIsNotNone(self.view()["hint"])
        turn = self.move(0, 2)
        self.assertFalse(turn.finished)
        self.assertIsNone(self.data["hint"])
        self.assertIsNone(self.view()["hint"])
        self.assertEqual(self.data["hint_count"], 1)

    def test_events_and_seq_increment_on_moves(self):
        self.move(0, 1)
        self.move(0, 2)
        self.move(1, 2)
        self.assertEqual(self.data["moves"], 3)
        self.assertEqual(self.data["event_seq"], 3)
        self.assertEqual(self.data["last_event"]["seq"], 3)
        self.assertEqual(self.data["last_event"],
                         {"seq": 3, "type": "move", "from": 1, "to": 2, "disc": 1})
        self.assertEqual(self.data["pegs"], [[4, 3], [], [2, 1]])
        self.assertEqual(self.view()["progress"], 2)
        self.assertEqual(self.view()["settled"], 0)


# --------------------------------------------------------------------------- winning
class WinTests(HanoiTestBase):
    def test_known_optimal_solution_wins_each_level(self):
        for difficulty in DIFFICULTY_IDS:
            with self.subTest(difficulty=difficulty):
                game, clock, data = make_game(difficulty)
                discs = LEVEL_DISCS[difficulty]
                pairs = optimal_sequence(discs)
                self.assertEqual(len(pairs), LEVEL_MIN[difficulty])
                last_turn = None
                for index, (source, target) in enumerate(pairs):
                    clock.now = 1000.0 + index * 0.8
                    turn = game.advance(data, move_json(source, target), BoomRng())
                    if index < len(pairs) - 1:
                        self.assertFalse(turn.finished, f"won too early after {index + 1} moves")
                        self.assertEqual(data["status"], "playing")
                        self.assertFalse(game.public(data)["finished"])
                    last_turn = turn
                self.assertTrue(last_turn.finished)
                self.assertEqual(last_turn.outcome, "puzzle_win")
                self.assertEqual(data["status"], "won")
                self.assertEqual(data["pegs"], goal_pegs(discs))
                self.assertEqual(data["moves"], LEVEL_MIN[difficulty])
                self.assertEqual(data["started_at"], 1000.0)
                self.assertEqual(data["ended_at"], 1000.0 + 0.8 * (len(pairs) - 1))
                self.assertIsNone(data["hint"])
                view = game.public(data)
                self.assertIs(view["finished"], True)
                self.assertEqual(view["outcome"], "puzzle_win")
                self.assertEqual(view["status"], "won")
                self.assertEqual(view["pegs"], goal_pegs(discs))
                self.assertEqual(view["moves"], LEVEL_MIN[difficulty])
                self.assertEqual(view["progress"], discs)
                self.assertEqual(view["settled"], discs)
                self.assertIs(view["undo_available"], False)
                self.assertIsNone(view["hint"])
                self.assertEqual(view["last_event"]["type"], "win")
                self.assertEqual(view["last_event"]["moves"], view["moves"])
                self.assertEqual(view["last_event"]["elapsed"], view["elapsed"])
                self.assertEqual(view["last_move"],
                                 {"type": "win", "from": pairs[-1][0], "to": pairs[-1][1], "disc": 1})
                self.assertEqual(view["best_moves"], LEVEL_MIN[difficulty])
                self.assertEqual(view["best_time"], max(1, int(0.8 * (len(pairs) - 1))))
                self.assertIs(view["new_best"], True)
                self.assertIs(view["new_best_moves"], True)
                self.assertIs(view["new_best_time"], True)
                self.assertIn("挑战完成", last_turn.facts)
                text = json.dumps(view, ensure_ascii=False, allow_nan=False)
                self.assertEqual(json.loads(text), view)

    def test_partial_goal_is_not_a_win(self):
        data = self.data_for("easy")
        pairs = optimal_sequence(3)[:6]
        self.play(data, pairs)
        self.assertEqual(data["pegs"], [[1], [], [3, 2]])
        self.assertEqual(data["status"], "playing")
        view = self.game.public(data)
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["progress"], 2)
        self.assertEqual(view["settled"], 2)
        self.assertNotIn("challenge", view["status"])
        turn = self.game.advance(data, move_json(*optimal_sequence(3)[-1]), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")

    def test_win_freezes_clock_and_clears_hint(self):
        data = self.data_for("easy")
        pairs = optimal_sequence(3)
        self.play(data, pairs[:-1])
        self.game.hint(data)
        self.assertIsNotNone(data["hint"])
        clock_start = data["started_at"]
        self.clock.now = 1000.0 + 25.0
        turn = self.game.advance(data, move_json(*pairs[-1]), self.rng)
        self.assertTrue(turn.finished)
        self.assertIsNone(data["hint"])
        self.assertEqual(data["ended_at"], 1025.0)
        self.assertEqual(data["started_at"], clock_start)
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 25)
        self.assertEqual(view["best_time"], 25)
        self.clock.now = 5000.0
        view_again = self.game.public(data)
        self.assertEqual(view_again["elapsed"], 25)
        self.assertEqual(view_again["best_time"], 25)
        self.assertEqual(view_again["started_at"], clock_start)

    def test_actions_after_win_are_ignored(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=5.0)
        self.assertEqual(data["status"], "won")
        before = snapshot(data)
        view_before = self.view(data)
        for payload in (
            move_json(0, 1), move_json(0, 2), move_json(2, 1),
            '{"action":"undo"}', '{"action":"reset"}',
            '{"action":"level","value":"classic"}', '{"action":"level","value":"easy"}',
            '{"action":"move","from":0,"to":0}', "{",
        ):
            with self.subTest(payload=payload):
                turn = self.game.advance(data, payload, self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.facts)
                self.assertFalse(turn.finished)
                self.assertEqual(data, before)
        self.assertEqual(self.view(data), view_before)
        hint_turn = self.game.hint(data)
        self.assertIn("过关", hint_turn.facts)
        self.assertEqual(data, before)
        concede_turn = self.game.concede(data)
        self.assertTrue(concede_turn.finished)
        self.assertEqual(concede_turn.outcome, "puzzle_win")
        self.assertEqual(data, before)

    def test_finish_public_snapshot_is_serialisable(self):
        data = self.data_for("expert")
        self.win(data, "expert", elapsed=9.0)
        view = self.view(data)
        text = json.dumps(view, ensure_ascii=False, allow_nan=False)
        self.assertEqual(json.loads(text), view)
        self.assertEqual(view["last_event"]["type"], "win")
        self.assertEqual(set(view["last_event"]),
                         {"seq", "type", "from", "to", "disc", "new_best", "new_best_moves",
                          "new_best_time", "moves", "elapsed"})
        self.assertEqual(set(view["last_move"]), {"type", "from", "to", "disc"})

    def test_win_from_a_shuffled_but_optimal_state(self):
        # An off-path state reachable by legal moves can still be finished; only
        # the shortest path matters for hints, not for the win condition.
        data = self.data_for("easy")
        self.play(data, [(0, 1), (1, 0)] + optimal_sequence(3)[:6])
        self.assertEqual(data["pegs"], [[1], [], [3, 2]])
        self.assertEqual(data["moves"], 8)
        self.assertFalse(self.game.public(data)["finished"])
        turn = self.game.advance(data, move_json(0, 2), self.rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["pegs"], goal_pegs(3))
        self.assertEqual(data["moves"], 9)


# --------------------------------------------------------------------------- undo
class UndoTests(HanoiTestBase):
    def test_undo_restores_previous_board_and_moves(self):
        self.move(0, 2)
        self.move(0, 1)
        self.move(2, 1)
        self.assertEqual(self.data["pegs"], [[4, 3], [2, 1], []])
        self.assertEqual(self.data["moves"], 3)
        started = self.data["started_at"]
        before = snapshot(self.data)
        turn = self.advance('{"action":"undo"}')
        self.assertFalse(turn.finished)
        self.assertIn("撤销", turn.facts)
        self.assertEqual(self.data["pegs"], [[4, 3], [2], [1]])
        self.assertEqual(self.data["moves"], 2)
        self.assertEqual(self.data["history"], before["history"][:-1])
        self.assertEqual(self.data["status"], "playing")
        self.assertEqual(self.data["started_at"], started)
        self.assertEqual(self.data["last_event"],
                         {"seq": before["event_seq"] + 1, "type": "undo", "from": 1, "to": 2, "disc": 1})
        view = self.view()
        self.assertEqual(view["last_move"],
                         {"type": "undo", "from": 1, "to": 2, "disc": 1})
        self.assertEqual(view["moves"], 2)
        self.assertEqual(view["pegs"], [[4, 3], [2], [1]])
        self.assertIs(view["undo_available"], True)

    def test_undo_first_move_returns_to_initial_but_keeps_clock_and_lock(self):
        self.move(0, 2)
        self.clock.now = 1007.0
        turn = self.advance('{"action":"undo"}')
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["pegs"], initial_pegs(4))
        self.assertEqual(self.data["moves"], 0)
        self.assertEqual(self.data["history"], [])
        self.assertEqual(self.data["status"], "playing")
        self.assertEqual(self.data["started_at"], 1000.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertEqual(self.data["last_event"],
                         {"seq": 2, "type": "undo", "from": 2, "to": 0, "disc": 1})
        view = self.view()
        self.assertEqual(view["elapsed"], 7)
        self.assertIs(view["undo_available"], False)
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")
        self.assertIn("计时不会倒退", turn.facts)
        self.assertIn("锁定", turn.facts)
        before = snapshot(self.data)
        rejected = self.advance('{"action":"level","value":"easy"}')
        self.assertIn("锁定", rejected.facts)
        self.assertEqual(self.data, before)
        self.clock.now = 1010.0
        self.assertFalse(self.advance('{"action":"undo"}').finished)
        self.assertEqual(self.data, before)

    def test_undo_without_history_is_a_noop(self):
        before = snapshot(self.data)
        turn = self.advance('{"action":"undo"}')
        self.assertIn("还没有", turn.facts)
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["event_seq"], 0)
        self.move(0, 2)
        self.advance('{"action":"undo"}')
        after_first = snapshot(self.data)
        turn = self.advance('{"action":"undo"}')
        self.assertIn("还没有", turn.facts)
        self.assertEqual(self.data, after_first)

    def test_undo_is_rejected_after_win_or_stop(self):
        self.win(self.data, "classic", elapsed=4.0)
        before = snapshot(self.data)
        turn = self.advance('{"action":"undo"}')
        self.assertIn("过关", turn.facts)
        self.assertEqual(self.data, before)
        game, clock, data = make_game("easy")
        game.advance(data, move_json(0, 2), BoomRng())
        game.concede(data)
        before = snapshot(data)
        turn = game.advance(data, '{"action":"undo"}', BoomRng())
        self.assertIn("收起来", turn.facts)
        self.assertEqual(data, before)

    def test_undo_clears_hint_and_keeps_hint_count(self):
        self.move(0, 2)
        self.game.hint(self.data)
        self.assertEqual(self.data["hint_count"], 1)
        self.assertIsNotNone(self.data["hint"])
        self.advance('{"action":"undo"}')
        self.assertIsNone(self.data["hint"])
        self.assertIsNone(self.view()["hint"])
        self.assertEqual(self.data["hint_count"], 1)
        self.assertEqual(self.data["last_event"]["type"], "undo")
        self.game.hint(self.data)
        self.assertEqual(self.data["hint_count"], 2)

    def test_undo_history_is_bounded(self):
        data = self.data_for("easy")
        total = 1 + 2 * ((UNDO_LIMIT + 25 - 1) // 2)
        self.assertEqual(total, UNDO_LIMIT + 25)
        self.game.advance(data, move_json(0, 1), self.rng)  # disc 1: A -> B
        for step in range(total - 1):
            source, target = (1, 0) if step % 2 == 0 else (0, 1)
            self.game.advance(data, move_json(source, target), self.rng)
        self.assertEqual(data["moves"], total)
        self.assertEqual(len(data["history"]), UNDO_LIMIT)
        self.assertNotIn("history", self.view(data))
        for expected_moves in range(total - 1, total - 1 - UNDO_LIMIT, -1):
            turn = self.game.advance(data, '{"action":"undo"}', self.rng)
            self.assertFalse(turn.finished)
            self.assertEqual(data["moves"], expected_moves)
        self.assertEqual(data["moves"], total - UNDO_LIMIT)
        self.assertEqual(data["history"], [])
        self.assertEqual(data["pegs"], [[3, 2], [1], []])
        self.assertEqual(data["status"], "playing")
        before = snapshot(data)
        turn = self.game.advance(data, '{"action":"undo"}', self.rng)
        self.assertIn("还没有", turn.facts)
        self.assertEqual(data, before)
        self.assertIn("锁定", self.game.advance(data, '{"action":"level","value":"classic"}', self.rng).facts)

    def test_undo_history_without_move_metadata_derives_the_disc(self):
        self.move(0, 2)
        self.move(0, 1)
        self.assertEqual(self.data["pegs"], [[4, 3], [2], [1]])
        for entry in self.data["history"]:
            entry.pop("move")
        turn = self.advance('{"action":"undo"}')
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["pegs"], [[4, 3, 2], [], [1]])
        self.assertEqual(self.data["moves"], 1)
        self.assertEqual(self.data["last_event"],
                         {"seq": 3, "type": "undo", "from": 1, "to": 0, "disc": 2})

    def test_undo_then_continue_playing(self):
        self.move(0, 2)
        self.move(0, 1)
        self.advance('{"action":"undo"}')
        self.assertEqual(self.data["pegs"], [[4, 3, 2], [], [1]])
        turn = self.move(2, 1)
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["pegs"], [[4, 3, 2], [1], []])
        self.assertEqual(self.data["moves"], 2)
        self.assertEqual(self.view()["last_event"],
                         {"seq": 4, "type": "move", "from": 2, "to": 1, "disc": 1})
        self.assertEqual(len(self.data["history"]), 2)

    def test_undo_after_reset_is_rejected(self):
        self.move(0, 2)
        self.advance('{"action":"reset"}')
        before = snapshot(self.data)
        turn = self.advance('{"action":"undo"}')
        self.assertIn("还没有", turn.facts)
        self.assertEqual(self.data, before)
        self.assertEqual(self.data["status"], "ready")


# --------------------------------------------------------------------------- reset
class ResetTests(HanoiTestBase):
    def test_reset_returns_current_level_to_ready(self):
        data = self.data_for("easy")
        self.game.advance(data, move_json(0, 2), self.rng)
        self.clock.now = 1006.0
        self.game.hint(data)
        self.assertEqual(data["status"], "playing")
        seq_before = data["event_seq"]
        turn = self.game.advance(data, '{"action":"reset"}', self.rng)
        self.assertFalse(turn.finished)
        self.assertIn("重置", turn.facts)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["discs"], 3)
        self.assertEqual(data["pegs"], initial_pegs(3))
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["history"], [])
        self.assertIsNone(data["hint"])
        self.assertEqual(data["hint_count"], 0)
        self.assertIsNone(data["started_at"])
        self.assertIsNone(data["ended_at"])
        self.assertIsNone(data["paused_at"])
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["event_seq"], seq_before + 1)
        self.assertEqual(data["last_event"],
                         {"seq": seq_before + 1, "type": "reset", "difficulty": "easy", "discs": 3})
        self.clock.now = 1100.0
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["started_at"])
        self.assertIs(view["undo_available"], False)
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["last_event"]["type"], "reset")

    def test_reset_keeps_current_level_and_all_bests(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=5.0)
        view = game.public(data)
        self.assertEqual(view["best_moves"], 7)
        self.assertEqual(view["best_time"], 5)
        fresh = game.restart({}, BoomRng(), view)
        clock.now = 2000.0
        game.advance(fresh, move_json(0, 2), BoomRng())
        turn = game.advance(fresh, '{"action":"reset"}', BoomRng())
        self.assertFalse(turn.finished)
        after = game.public(fresh)
        self.assertEqual(after["difficulty"], "easy")
        self.assertEqual(after["status"], "ready")
        self.assertEqual(after["moves"], 0)
        self.assertEqual(after["best_moves"], 7)
        self.assertEqual(after["best_time"], 5)
        self.assertEqual(after["best_moves_all"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(after["best_times"], {"easy": 5, "classic": None, "expert": None})
        self.assertEqual(after["pegs"], initial_pegs(3))

    def test_reset_on_ready_is_allowed_and_keeps_bests(self):
        data = self.data_for("classic")
        data["best_moves"]["classic"] = 20
        data["best_times"]["classic"] = 30
        before = snapshot(data)
        turn = self.game.advance(data, '{"action":"reset"}', self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["pegs"], initial_pegs(4))
        self.assertEqual(data["status"], "ready")
        self.assertEqual(data["best_moves"]["classic"], 20)
        self.assertEqual(data["best_times"]["classic"], 30)
        self.assertEqual(data["event_seq"], before["event_seq"] + 1)
        self.assertEqual(data["last_event"]["type"], "reset")
        self.assertEqual(data["last_event"]["seq"], before["event_seq"] + 1)

    def test_reset_after_first_move_unlocks_difficulty_again(self):
        data = self.data_for("classic")
        self.game.advance(data, move_json(0, 2), self.rng)
        before = snapshot(data)
        rejected = self.game.advance(data, '{"action":"level","value":"easy"}', self.rng)
        self.assertIn("锁定", rejected.facts)
        self.assertEqual(data, before)
        self.game.advance(data, '{"action":"reset"}', self.rng)
        turn = self.game.advance(data, '{"action":"level","value":"easy"}', self.rng)
        self.assertIn("切换到", turn.facts)
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(data["pegs"], initial_pegs(3))
        self.assertEqual(data["status"], "ready")
        self.assertIsNone(data["started_at"])

    def test_reset_is_rejected_after_win_or_stop(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=3.0)
        before = snapshot(data)
        turn = self.game.advance(data, '{"action":"reset"}', self.rng)
        self.assertIn("过关", turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(data["status"], "won")
        game, clock, stopped = make_game("easy")
        game.advance(stopped, move_json(0, 2), BoomRng())
        game.concede(stopped)
        before = snapshot(stopped)
        turn = game.advance(stopped, '{"action":"reset"}', BoomRng())
        self.assertIn("收起来", turn.facts)
        self.assertEqual(stopped, before)
        self.assertEqual(stopped["status"], "stopped")

    def test_reset_clears_pause_marker_and_clock(self):
        self.move(0, 2)
        self.game.on_pause(self.data, 1005.0)
        self.clock.now = 1500.0
        self.assertEqual(self.view()["elapsed"], 5)
        turn = self.advance('{"action":"reset"}')
        self.assertFalse(turn.finished)
        self.assertIsNone(self.data["paused_at"])
        self.assertIsNone(self.data["started_at"])
        self.assertEqual(self.data["status"], "ready")
        self.clock.now = 2000.0
        self.assertEqual(self.view()["elapsed"], 0)

    def test_reset_twice_and_switch_again(self):
        first = self.advance('{"action":"reset"}')
        second = self.advance('{"action":"reset"}')
        self.assertFalse(first.finished)
        self.assertFalse(second.finished)
        self.assertEqual(self.data["event_seq"], 2)
        self.assertEqual(self.data["last_event"],
                         {"seq": 2, "type": "reset", "difficulty": "classic", "discs": 4})
        self.assertEqual(self.data["pegs"], initial_pegs(4))


# --------------------------------------------------------------------------- levels
class LevelTests(HanoiTestBase):
    def test_switch_levels_before_first_move(self):
        turn = self.advance('{"action":"level","value":"easy"}')
        self.assertFalse(turn.finished)
        self.assertIn("切换到", turn.facts)
        self.assertEqual(self.data["difficulty"], "easy")
        self.assertEqual(self.data["discs"], 3)
        self.assertEqual(self.data["pegs"], initial_pegs(3))
        self.assertEqual(self.data["status"], "ready")
        self.assertIsNone(self.data["started_at"])
        self.assertEqual(self.data["moves"], 0)
        self.assertEqual(self.data["history"], [])
        self.assertEqual(self.data["event_seq"], 1)
        self.assertEqual(self.data["last_event"],
                         {"seq": 1, "type": "level", "difficulty": "easy", "discs": 3})
        view = self.view()
        self.assertEqual(view["discs"], 3)
        self.assertEqual(view["min_moves"], 7)
        self.assertEqual(view["difficulty_name"], "轻松")

        turn = self.advance('{"action":"level","value":"expert"}')
        self.assertIn("切换到", turn.facts)
        self.assertEqual(self.data["pegs"], initial_pegs(5))
        self.assertEqual(self.view()["min_moves"], 31)
        self.assertEqual(self.data["event_seq"], 2)

        turn = self.advance('{"action":"level","value":"classic"}')
        self.assertIn("切换到", turn.facts)
        self.assertEqual(self.data["pegs"], initial_pegs(4))
        self.assertEqual(self.view()["min_moves"], 15)
        self.assertEqual(self.data["event_seq"], 3)
        self.assertEqual(self.data["last_event"]["difficulty"], "classic")

    def test_level_switch_keeps_bests_and_clears_hint(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=4.0)
        view = game.public(data)
        fresh = game.restart({}, BoomRng(), view)
        clock.now = 2000.0
        game.hint(fresh)
        self.assertIsNotNone(fresh["hint"])
        game.advance(fresh, '{"action":"level","value":"classic"}', BoomRng())
        after = game.public(fresh)
        self.assertEqual(after["difficulty"], "classic")
        self.assertEqual(after["pegs"], initial_pegs(4))
        self.assertIsNone(after["hint"])
        self.assertEqual(fresh["hint_count"], 0)
        self.assertEqual(after["best_moves_all"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(after["best_times"], {"easy": 4, "classic": None, "expert": None})
        game.advance(fresh, '{"action":"level","value":"expert"}', BoomRng())
        after = game.public(fresh)
        self.assertEqual(after["difficulty"], "expert")
        self.assertEqual(after["best_moves_all"]["easy"], 7)
        self.assertEqual(after["best_times"]["easy"], 4)

    def test_level_locked_after_first_legal_move(self):
        data = self.data_for("easy")
        self.game.advance(data, move_json(0, 2), self.rng)
        before = snapshot(data)
        for value in ("classic", "expert", "easy"):
            with self.subTest(value=value):
                turn = self.game.advance(
                    data, json.dumps({"action": "level", "value": value}), self.rng)
                self.assertFalse(turn.finished)
                self.assertIn("锁定", turn.facts)
                self.assertEqual(data, before)
                self.assertEqual(data["event_seq"], before["event_seq"])

    def test_level_stays_locked_after_undo_to_zero_moves(self):
        data = self.data_for("easy")
        self.game.advance(data, move_json(0, 2), self.rng)
        self.game.advance(data, '{"action":"undo"}', self.rng)
        self.assertEqual(data["moves"], 0)
        self.assertEqual(data["status"], "playing")
        before = snapshot(data)
        turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data, before)
        self.assertEqual(self.game.public(data)["discs"], 3)

    def test_same_level_switch_is_a_noop(self):
        self.advance('{"action":"level","value":"easy"}')
        before = snapshot(self.data)
        self.game.hint(self.data)
        hinted = snapshot(self.data)
        turn = self.advance('{"action":"level","value":"easy"}')
        self.assertIn("当前已经是", turn.facts)
        self.assertEqual(self.data, hinted)
        self.assertIsNotNone(self.data["hint"])
        # Rejected while ready => hint stays, and nothing else changed.
        self.assertNotEqual(hinted, before)

    def test_level_switch_rejected_after_win_or_stop(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=2.0)
        before = snapshot(data)
        turn = self.game.advance(data, '{"action":"level","value":"classic"}', self.rng)
        self.assertIn("锁定", turn.facts)
        self.assertEqual(data, before)
        game, clock, stopped = make_game("easy")
        game.concede(stopped)
        before = snapshot(stopped)
        turn = game.advance(stopped, '{"action":"level","value":"classic"}', BoomRng())
        self.assertIn("锁定", turn.facts)
        self.assertEqual(stopped, before)

    def test_hint_does_not_lock_the_level(self):
        self.game.hint(self.data)
        self.assertEqual(self.data["status"], "ready")
        turn = self.advance('{"action":"level","value":"easy"}')
        self.assertIn("切换到", turn.facts)
        self.assertEqual(self.data["difficulty"], "easy")
        self.assertEqual(self.data["pegs"], initial_pegs(3))

    def test_invalid_level_payloads_are_rejected(self):
        before = snapshot(self.data)
        payloads = [
            '{"action":"level"}', '{"action":"level","value":"hard"}',
            '{"action":"level","value":"Easy"}', '{"action":"level","value":" easy"}',
            '{"action":"level","value":null}', '{"action":"level","value":3}',
            '{"action":"level","value":true}', '{"action":"level","value":["easy"]}',
            '{"action":"level","value":"easy","extra":1}',
            '{"action":"level","value":"easy","from":0,"to":2}', '{"value":"easy"}',
            '{"level":"easy"}',
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                turn = self.game.advance(self.data, payload, self.rng)
                self.assertFalse(turn.finished)
                self.assertTrue(turn.facts)
                self.assertEqual(self.data, before)
        self.assertEqual(self.data["discs"], 4)

    def test_each_level_state_survives_json_roundtrip(self):
        for difficulty in DIFFICULTY_IDS:
            with self.subTest(difficulty=difficulty):
                data = self.data_for(difficulty)
                data = json.loads(json.dumps(data))
                view = self.game.public(data)
                self.assertEqual(view["difficulty"], difficulty)
                turn = self.game.advance(data, move_json(0, 2), self.rng)
                self.assertFalse(turn.finished)
                self.assertEqual(data["status"], "playing")


# --------------------------------------------------------------------------- timer
class TimerTests(HanoiTestBase):
    def test_clock_starts_only_at_first_legal_move(self):
        self.game.hint(self.data)
        self.move(0, 0)
        self.move(1, 2)
        self.assertIsNone(self.data["started_at"])
        self.assertEqual(self.data["status"], "ready")
        self.clock.now = 2000.0
        self.move(0, 2)
        self.assertEqual(self.data["started_at"], 2000.0)
        self.assertEqual(self.data["status"], "playing")
        self.assertEqual(self.data["ended_at"], None)
        self.assertEqual(self.data["paused_at"], None)
        self.assertEqual(self.view()["elapsed"], 0)

    def test_elapsed_counts_whole_seconds(self):
        self.move(0, 2)
        for now, expected in ((1000.0, 0), (1000.999, 0), (1001.0, 1), (1004.999, 4),
                              (1005.0, 5), (1005.9, 5), (1060.25, 60)):
            with self.subTest(now=now):
                self.clock.now = now
                elapsed = self.view()["elapsed"]
                self.assertEqual(elapsed, expected)
                self.assertIs(type(elapsed), int)

    def test_elapsed_uses_injected_clock(self):
        self.clock.now = 50000.0
        self.move(0, 2)
        self.assertEqual(self.data["started_at"], 50000.0)
        self.clock.now = 50007.9
        self.assertEqual(self.view()["elapsed"], 7)
        self.assertEqual(self.view()["started_at"], 50000.0)

    def test_pause_freezes_and_resume_shifts_the_start(self):
        self.move(0, 2)
        self.clock.now = 1012.0
        self.assertEqual(self.view()["elapsed"], 12)
        self.game.on_pause(self.data, 1012.0)
        self.assertEqual(self.data["paused_at"], 1012.0)
        self.clock.now = 2000.0
        self.assertEqual(self.view()["elapsed"], 12)
        self.assertEqual(self.data["started_at"], 1000.0)
        self.game.on_pause(self.data, 1700.0)
        self.assertEqual(self.data["paused_at"], 1012.0)
        self.game.on_resume(self.data, 2000.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertEqual(self.data["started_at"], 1988.0)
        self.assertEqual(self.view()["elapsed"], 12)
        self.clock.now = 2005.0
        self.assertEqual(self.view()["elapsed"], 17)
        self.game.on_resume(self.data, 2010.0)
        self.assertEqual(self.data["started_at"], 1988.0)
        self.clock.now = 2011.0
        self.assertEqual(self.view()["elapsed"], 23)

    def test_pause_before_first_move_is_a_noop(self):
        before = snapshot(self.data)
        for now in (1000.0, 1005.0, 2000):
            self.game.on_pause(self.data, now)
        self.assertEqual(self.data, before)
        self.assertIsNone(self.data["paused_at"])
        self.assertEqual(self.view()["elapsed"], 0)

    def test_pause_with_invalid_or_early_times_is_ignored(self):
        self.move(0, 2)
        for now in (None, "1005", True, float("nan"), float("inf"), 999.0, 900.0):
            with self.subTest(now=now):
                self.game.on_pause(self.data, now)
                self.assertIsNone(self.data["paused_at"])
        self.assertFalse(self.data.get("paused_at"))
        self.clock.now = 1040.0
        self.assertEqual(self.view()["elapsed"], 40)
        self.game.on_pause(self.data, 1040.0)
        self.assertEqual(self.data["paused_at"], 1040.0)
        self.clock.now = 1100.0
        self.assertEqual(self.view()["elapsed"], 40)

    def test_resume_without_pause_or_repeated_is_a_noop(self):
        self.game.on_resume(self.data, 1000.0)
        self.assertEqual(self.data["started_at"], None)
        self.move(0, 2)
        self.game.on_resume(self.data, 1010.0)
        self.assertEqual(self.data["started_at"], 1000.0)
        self.assertEqual(self.data["paused_at"], None)
        self.clock.now = 1020.0
        self.assertEqual(self.view()["elapsed"], 20)

    def test_resume_with_invalid_now_keeps_the_frozen_marker(self):
        self.move(0, 2)
        self.clock.now = 1010.0
        self.game.on_pause(self.data, 1010.0)
        self.clock.now = 1050.0
        for now in (None, "soon", True, float("nan"), float("inf")):
            with self.subTest(now=now):
                self.game.on_resume(self.data, now)
                self.assertEqual(self.data["paused_at"], 1010.0)
                self.assertEqual(self.view()["elapsed"], 10)
        self.game.on_resume(self.data, 1050.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertEqual(self.data["started_at"], 1040.0)
        self.assertEqual(self.view()["elapsed"], 10)
        self.clock.now = 1054.0
        self.assertEqual(self.view()["elapsed"], 14)

    def test_malformed_pause_marker_is_cleared_on_resume(self):
        self.move(0, 2)
        self.data["paused_at"] = "not-a-time"
        self.clock.now = 1005.0
        self.assertEqual(self.view()["elapsed"], 5)
        self.game.on_resume(self.data, 1006.0)
        self.assertIsNone(self.data["paused_at"])
        self.clock.now = 1007.0
        self.assertEqual(self.view()["elapsed"], 7)

    def test_stale_pause_marker_before_start_is_ignored_and_replaced(self):
        self.move(0, 2)
        self.data["paused_at"] = 990.0
        self.clock.now = 1005.0
        self.assertEqual(self.view()["elapsed"], 5)
        self.game.on_pause(self.data, 1006.0)
        self.assertEqual(self.data["paused_at"], 1006.0)
        self.clock.now = 1020.0
        self.assertEqual(self.view()["elapsed"], 6)
        self.game.on_resume(self.data, 1020.0)
        self.assertEqual(self.data["started_at"], 1014.0)
        self.assertEqual(self.view()["elapsed"], 6)

    def test_multiple_pause_cycles_exclude_every_paused_span(self):
        self.move(0, 2)
        self.clock.now = 1003.0
        self.game.on_pause(self.data, 1003.0)
        self.clock.now = 1010.0
        self.game.on_resume(self.data, 1010.0)
        self.assertEqual(self.data["started_at"], 1007.0)
        self.clock.now = 1012.0
        self.assertEqual(self.view()["elapsed"], 5)
        self.game.on_pause(self.data, 1012.0)
        self.clock.now = 1030.0
        self.assertEqual(self.view()["elapsed"], 5)
        self.game.on_resume(self.data, 1030.0)
        self.assertEqual(self.data["started_at"], 1025.0)
        self.assertEqual(self.view()["elapsed"], 5)
        self.clock.now = 1032.0
        self.assertEqual(self.view()["elapsed"], 7)

    def test_win_freezes_elapsed(self):
        data = self.data_for("easy")
        turn, _ = self.win(data, "easy", elapsed=10.6)
        self.assertTrue(turn.finished)
        self.assertEqual(data["ended_at"], 1010.6)
        self.assertEqual(self.game.public(data)["elapsed"], 10)
        self.clock.now = 9000.0
        self.assertEqual(self.game.public(data)["elapsed"], 10)

    def test_concede_freezes_elapsed(self):
        self.move(0, 2)
        self.clock.now = 1007.0
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(self.data["ended_at"], 1007.0)
        self.assertEqual(self.view()["elapsed"], 7)
        self.clock.now = 5000.0
        self.assertEqual(self.view()["elapsed"], 7)

    def test_concede_while_paused_freezes_at_pause_time(self):
        self.move(0, 2)
        self.clock.now = 1005.0
        self.game.on_pause(self.data, 1005.0)
        self.clock.now = 1500.0
        self.game.concede(self.data)
        self.assertEqual(self.data["ended_at"], 1500.0)
        self.assertEqual(self.view()["elapsed"], 5)
        self.clock.now = 2000.0
        self.assertEqual(self.view()["elapsed"], 5)
        self.game.on_resume(self.data, 2000.0)
        self.assertIsNone(self.data["paused_at"])
        self.assertEqual(self.view()["elapsed"], 5)

    def test_pause_after_terminal_is_a_noop(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=4.0)
        before = snapshot(data)
        self.game.on_pause(data, 5000.0)
        self.assertEqual(data, before)
        self.assertIsNone(data["paused_at"])
        game, clock, stopped = make_game("easy")
        game.concede(stopped)
        before = snapshot(stopped)
        game.on_pause(stopped, 5000.0)
        self.assertEqual(stopped, before)

    def test_invalid_started_at_is_safe_in_public(self):
        for bad in ("bad", True, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                data = self.game.start({}, self.rng)
                data["started_at"] = bad
                view = self.game.public(data)
                self.assertIsNone(view["started_at"])
                self.assertEqual(view["elapsed"], 0)
                self.assertIs(view["finished"], False)
                json.dumps(view, ensure_ascii=False, allow_nan=False)

    def test_pause_and_resume_tolerate_junk_states(self):
        for junk in (None, [], "state", 5, True):
            with self.subTest(junk=repr(junk)):
                self.game.on_pause(junk, 1000.0)
                self.game.on_resume(junk, 1000.0)
        data = {}
        self.game.on_pause(data, 1000.0)
        self.game.on_resume(data, 1000.0)
        self.assertEqual(data, {})


# --------------------------------------------------------------------------- hints
class HintTests(HanoiTestBase):
    def _check_hint_for_layout(self, game, template, pegs, difficulty):
        discs = LEVEL_DISCS[difficulty]
        expected = oracle_distance(pegs, discs)
        self.assertIsNotNone(expected)
        data = copy.deepcopy(template)
        data["pegs"] = [list(copy.deepcopy(peg)) for peg in pegs]
        before = snapshot(data)
        turn = game.hint(data)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts)
        self.assertFalse(turn.finished)
        view = game.public(data)

        options = optimal_moves(pegs, discs)
        self.assertTrue(all(move in legal_moves_for(pegs) for move in options))
        if expected == 0:
            self.assertEqual(options, [])
            self.assertIsNone(view["hint"])
            self.assertEqual(data, before)
            return 0
        self.assertEqual(len(options), 1, f"expected a unique optimal move from {pegs}")
        hint = view["hint"]
        self.assertIsNotNone(hint)
        self.assertEqual(set(hint), HINT_KEYS)
        self.assertEqual((hint["from"], hint["to"]), options[0])
        self.assertIn((hint["from"], hint["to"]), legal_moves_for(pegs))
        self.assertEqual(hint["from_name"], PEG_NAMES[hint["from"]])
        self.assertEqual(hint["to_name"], PEG_NAMES[hint["to"]])
        self.assertEqual(hint["disc"], pegs[hint["from"]][-1])
        self.assertEqual(hint["kind"], "optimal")
        self.assertEqual(oracle_distance(apply_move(pegs, hint["from"], hint["to"]), discs),
                         expected - 1)
        for key in before:
            if key in {"hint", "hint_count", "event_seq", "last_event"}:
                continue
            self.assertEqual(data[key], before[key], f"hint changed {key}")
        self.assertEqual(data["hint_count"], before["hint_count"] + 1)
        self.assertEqual(data["event_seq"], before["event_seq"] + 1)
        self.assertEqual(data["last_event"], {
            "seq": before["event_seq"] + 1, "type": "hint",
            "from": hint["from"], "to": hint["to"], "disc": hint["disc"],
        })
        self.assertIn(f"{hint['disc']} 号盘", hint["text"])
        self.assertIn(f"{PEG_NAMES[hint['from']]} 柱", hint["text"])
        self.assertIn(f"{PEG_NAMES[hint['to']]} 柱", hint["text"])
        self.assertIn("最优", hint["text"])
        self.assertIn("提示", turn.facts)
        self.assertIn("不计步", turn.facts)
        self.assertEqual(view["moves"], before["moves"])
        self.assertEqual(view["progress"], len(pegs[GOAL_PEG]))
        return 1

    def _check_every_state(self, difficulty):
        game, clock, template = make_game(difficulty, now=1000.0)
        template.update({"status": "playing", "moves": 1, "started_at": 1000.0})
        total = 0
        hinted = 0
        for pegs in all_configurations(LEVEL_DISCS[difficulty]):
            total += 1
            hinted += self._check_hint_for_layout(game, template, pegs, difficulty)
        self.assertEqual(total, 3 ** LEVEL_DISCS[difficulty])
        self.assertEqual(hinted, total - 1)

    def test_hint_is_bfs_optimal_for_every_three_disc_state(self):
        self._check_every_state("easy")

    def test_hint_is_bfs_optimal_for_every_four_disc_state(self):
        self._check_every_state("classic")

    def test_hint_is_bfs_optimal_for_every_five_disc_state(self):
        self._check_every_state("expert")

    def test_hint_on_fresh_ready_state_does_not_start_clock_or_lock(self):
        for difficulty in DIFFICULTY_IDS:
            with self.subTest(difficulty=difficulty):
                game, clock, data = make_game(difficulty)
                before = snapshot(data)
                turn = game.hint(data)
                self.assertFalse(turn.finished)
                view = game.public(data)
                hint = view["hint"]
                discs = LEVEL_DISCS[difficulty]
                self.assertIsNotNone(hint)
                self.assertEqual(hint["disc"], 1)
                self.assertEqual(oracle_distance(data["pegs"], discs), LEVEL_MIN[difficulty])
                self.assertEqual(
                    oracle_distance(apply_move(data["pegs"], hint["from"], hint["to"]), discs),
                    LEVEL_MIN[difficulty] - 1)
                self.assertEqual(data["status"], "ready")
                self.assertIsNone(data["started_at"])
                self.assertEqual(data["moves"], 0)
                self.assertEqual(view["elapsed"], 0)
                self.assertIsNone(view["started_at"])
                self.assertEqual(data["history"], [])
                self.assertEqual(data["best_moves"], before["best_moves"])
                self.assertEqual(data["best_times"], before["best_times"])
                self.assertEqual(data["pegs"], before["pegs"])
                self.assertIs(view["undo_available"], False)
                # It does not lock the level: switching is still allowed.
                switched = game.advance(data, '{"action":"level","value":"expert"}' if difficulty != "expert"
                                        else '{"action":"level","value":"easy"}', BoomRng())
                self.assertIn("切换到", switched.facts)
                self.assertIsNone(data["hint"])

    def test_hint_does_not_count_steps_or_mutate_history(self):
        self.play(self.data, [(0, 2), (0, 1)])
        self.clock.now = 1005.0
        before = snapshot(self.data)
        turn = self.game.hint(self.data)
        self.assertFalse(turn.finished)
        self.assertEqual(self.view()["moves"], 2)
        self.assertEqual(self.view()["elapsed"], 5)
        self.assertEqual(self.data["moves"], before["moves"])
        self.assertEqual(self.data["history"], before["history"])
        self.assertEqual(self.data["pegs"], before["pegs"])
        self.assertEqual(self.data["started_at"], before["started_at"])
        self.assertEqual(self.data["status"], before["status"])
        self.assertEqual(self.data["best_moves"], before["best_moves"])
        self.assertEqual(self.data["best_times"], before["best_times"])
        hint = self.view()["hint"]
        pegs = before["pegs"]
        distance = oracle_distance(pegs, 4)
        self.assertIsNotNone(distance)
        self.assertGreater(distance, 0)
        self.assertEqual(oracle_distance(apply_move(pegs, hint["from"], hint["to"]), 4),
                         distance - 1)

    def test_hint_follows_the_optimal_path_to_a_shortest_win(self):
        for difficulty in DIFFICULTY_IDS:
            with self.subTest(difficulty=difficulty):
                game, clock, data = make_game(difficulty)
                discs = LEVEL_DISCS[difficulty]
                distance = oracle_distance(data["pegs"], discs)
                steps = 0
                while not game.public(data)["finished"] and steps < 100:
                    hint = game.public(data)["hint"]
                    if hint is None:
                        self.assertTrue(game.hint(data).facts)
                        hint = game.public(data)["hint"]
                    self.assertIsNotNone(hint)
                    nxt = apply_move(data["pegs"], hint["from"], hint["to"])
                    self.assertEqual(oracle_distance(nxt, discs), distance - 1)
                    turn = game.advance(data, move_json(hint["from"], hint["to"]), BoomRng())
                    distance -= 1
                    steps += 1
                    self.assertNotEqual(turn.finished, distance != 0)
                self.assertEqual(steps, LEVEL_MIN[difficulty])
                self.assertEqual(distance, 0)
                view = game.public(data)
                self.assertIs(view["finished"], True)
                self.assertEqual(view["outcome"], "puzzle_win")
                self.assertEqual(view["moves"], LEVEL_MIN[difficulty])
                self.assertEqual(view["best_moves"], LEVEL_MIN[difficulty])
                self.assertEqual(view["best_time"], MIN_BEST_TIME)
                self.assertEqual(data["moves"], LEVEL_MIN[difficulty])

    def test_hint_counter_increments_and_keeps_the_unique_optimum(self):
        seen = []
        for round_number in range(1, 4):
            before = snapshot(self.data)
            turn = self.game.hint(self.data)
            self.assertIn("提示", turn.facts)
            view = self.view()
            hint = view["hint"]
            seen.append((hint["from"], hint["to"], hint["disc"]))
            self.assertEqual(self.data["hint_count"], round_number)
            self.assertEqual(self.data["event_seq"], before["event_seq"] + 1)
            self.assertEqual(self.data["last_event"]["seq"], before["event_seq"] + 1)
            self.assertEqual(self.data["pegs"], before["pegs"])
            self.assertEqual(self.data["history"], before["history"])
        self.assertEqual(len(set(seen)), 1, "the optimal move is unique from the initial board")
        self.assertEqual(seen[0][:2], optimal_moves(initial_pegs(4), 4)[0])
        stored = self.data["hint"]
        self.assertEqual(set(stored), {"from", "to", "disc", "kind", "text"})
        self.assertEqual((stored["from"], stored["to"], stored["disc"]), seen[0])

    def test_hint_is_cleared_by_every_legal_state_change(self):
        # A legal move clears it; invalid attempts and illegal moves keep it.
        self.game.hint(self.data)
        self.advance("{")
        self.assertIsNotNone(self.view()["hint"])
        self.move(0, 0)
        self.assertIsNotNone(self.view()["hint"])
        self.move(1, 2)
        self.assertIsNotNone(self.view()["hint"])
        self.move(0, 2)
        self.assertIsNone(self.view()["hint"])
        # undo clears it.
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.advance('{"action":"undo"}')
        self.assertIsNone(self.data["hint"])
        # reset clears it.
        self.move(0, 2)
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.advance('{"action":"reset"}')
        self.assertIsNone(self.data["hint"])
        # level switch clears it.
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.advance('{"action":"level","value":"easy"}')
        self.assertIsNone(self.data["hint"])
        self.assertIsNone(self.view()["hint"])
        # concede clears it.
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.game.concede(self.data)
        self.assertIsNone(self.data["hint"])
        # winning clears it.
        game, clock, data = make_game("easy")
        pairs = optimal_sequence(3)
        for source, target in pairs[:-1]:
            game.advance(data, move_json(source, target), BoomRng())
        game.hint(data)
        self.assertIsNotNone(data["hint"])
        turn = game.advance(data, move_json(*pairs[-1]), BoomRng())
        self.assertTrue(turn.finished)
        self.assertIsNone(data["hint"])

    def test_hint_after_win_or_stop_is_rejected_without_mutation(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=3.0)
        before = snapshot(data)
        turn = self.game.hint(data)
        self.assertFalse(turn.finished)
        self.assertIn("过关", turn.facts)
        self.assertEqual(data, before)
        self.assertIsNone(self.game.public(data)["hint"])
        game, clock, stopped = make_game("easy")
        game.advance(stopped, move_json(0, 2), BoomRng())
        game.concede(stopped)
        before = snapshot(stopped)
        turn = game.hint(stopped)
        self.assertIn("收起来", turn.facts)
        self.assertEqual(stopped, before)

    def test_hint_on_broken_states_is_safe(self):
        bad_states = [
            None, [], "x", 5, {}, {"pegs": "bad"},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "playing", "moves": 1, "started_at": 1000.0,
             "history": [{"pegs": [[3, 2, 1], [], []], "moves": 0, "extra": 1}][:0] + ["bad"]},
        ]
        for bad in bad_states:
            with self.subTest(bad=repr(bad)[:60]):
                before = snapshot(bad) if isinstance(bad, dict) else None
                turn = self.game.hint(bad)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.facts)
                if before is not None:
                    self.assertEqual(bad, before)

    def test_public_hint_is_a_copy(self):
        self.game.hint(self.data)
        view = self.view()
        hint = view["hint"]
        hint["from"] = 2
        hint["to"] = 0
        hint["text"] = "forged"
        view["hint"] = None
        stored = self.data["hint"]
        self.assertNotEqual(stored["from"], 2)
        self.assertNotEqual(stored["to"], 0)
        self.assertNotEqual(stored["text"], "forged")
        self.assertEqual(stored["text"], self.view()["hint"]["text"])

    def test_hint_library_helpers_validate_inputs(self):
        self.assertEqual(distance_to_goal(initial_pegs(3), 3), 7)
        self.assertEqual(distance_to_goal(goal_pegs(5), 5), 0)
        self.assertEqual(optimal_moves(goal_pegs(4), 4), [])
        self.assertEqual(optimal_moves(initial_pegs(4), 4), [(0, 1)])
        invalid = [
            ([[3, 2, 1], [], []], 4), ([[3, 2, 0], [], []], 3), ([[3, 2, 1], [3], []], 3),
            ([[1, 2, 3], [], []], 3), ([[4, 3, 2, 1], [], []], "4"),
            ([[4, 3, 2, 1], [], []], True), ([[4, 3, 2, 1], [], []], 0),
            ([[4, 3, 2, 1], [], []], 9), ("pegs", 3), (None, 3), ([[3, 2, 1], []], 3),
        ]
        for pegs, discs in invalid:
            with self.subTest(pegs=repr(pegs), discs=discs):
                self.assertIsNone(distance_to_goal(pegs, discs))
                self.assertEqual(optimal_moves(pegs, discs), [])
        self.assertEqual(len(oracle_distances(3)), 3 ** 3)
        self.assertEqual(len(oracle_distances(4)), 3 ** 4)
        self.assertEqual(len(oracle_distances(5)), 3 ** 5)


# --------------------------------------------------------------------------- best records
class BestRecordTests(HanoiTestBase):
    def test_first_win_records_best_moves_and_best_time(self):
        data = self.data_for("easy")
        turn, count = self.win(data, "easy", elapsed=10.4)
        self.assertTrue(turn.finished)
        self.assertEqual(count, 7)
        self.assertEqual(data["best_moves"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(data["best_times"], {"easy": 10, "classic": None, "expert": None})
        view = self.view(data)
        self.assertEqual(view["best_moves"], 7)
        self.assertEqual(view["best_time"], 10)
        self.assertEqual(view["best_moves_all"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(view["best_times"], {"easy": 10, "classic": None, "expert": None})
        self.assertIs(view["new_best"], True)
        self.assertIs(view["new_best_moves"], True)
        self.assertIs(view["new_best_time"], True)
        event = view["last_event"]
        self.assertIs(event["new_best"], True)
        self.assertIs(event["new_best_moves"], True)
        self.assertIs(event["new_best_time"], True)
        self.assertEqual(event["moves"], 7)
        self.assertEqual(event["elapsed"], 10)
        self.assertIn("刷新了「轻松」", turn.facts)
        self.assertIn("最佳步数 7 步", turn.facts)
        self.assertIn("最佳用时 10 秒", turn.facts)
        entries = {item["id"]: item for item in view["difficulties"]}
        self.assertEqual(entries["easy"], {"id": "easy", "name": "轻松", "discs": 3,
                                           "best_moves": 7, "best_time": 10})
        self.assertIsNone(entries["classic"]["best_moves"])

    def test_tie_or_slower_run_does_not_replace_any_record(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=10.0)
        view = game.public(data)
        self.assertEqual((view["best_moves"], view["best_time"]), (7, 10))

        clock.now = 2000.0
        second = game.restart({}, BoomRng(), view)
        turn, _ = play_win(game, second, "easy", clock, elapsed=10.0)
        after = game.public(second)
        self.assertEqual((after["best_moves"], after["best_time"]), (7, 10))
        self.assertIs(after["new_best"], False)
        self.assertIs(after["new_best_moves"], False)
        self.assertIs(after["new_best_time"], False)
        self.assertIs(after["last_event"]["new_best"], False)
        self.assertNotIn("刷新了", turn.facts)
        self.assertIn("没有刷新", turn.facts)

        clock.now = 3000.0
        third = game.restart({}, BoomRng(), after)
        play_win(game, third, "easy", clock, elapsed=25.0)
        worse = game.public(third)
        self.assertEqual((worse["best_moves"], worse["best_time"]), (7, 10))
        self.assertIs(worse["new_best"], False)
        self.assertIs(worse["new_best_moves"], False)
        self.assertIs(worse["new_best_time"], False)

    def test_faster_time_with_more_moves_updates_only_time(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=20.0)
        self.assertEqual((game.public(data)["best_moves"], game.public(data)["best_time"]), (7, 20))

        clock.now = 2000.0
        second = game.restart({}, BoomRng(), game.public(data))
        turn, count = play_win(game, second, "easy", clock, elapsed=8.0, wasted=2)
        self.assertEqual(count, 9)
        view = game.public(second)
        self.assertEqual(view["moves"], 9)
        self.assertEqual(view["best_moves"], 7)
        self.assertEqual(view["best_time"], 8)
        self.assertIs(view["new_best"], True)
        self.assertIs(view["new_best_moves"], False)
        self.assertIs(view["new_best_time"], True)
        self.assertIs(view["last_event"]["new_best_moves"], False)
        self.assertIs(view["last_event"]["new_best_time"], True)
        self.assertIn("刷新了「轻松」最佳用时 8 秒", turn.facts)

    def test_fewer_moves_with_slower_time_updates_only_moves(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=2.0, wasted=2)
        self.assertEqual((game.public(data)["best_moves"], game.public(data)["best_time"]), (9, 2))

        clock.now = 2000.0
        second = game.restart({}, BoomRng(), game.public(data))
        turn, count = play_win(game, second, "easy", clock, elapsed=20.0)
        self.assertEqual(count, 7)
        view = game.public(second)
        self.assertEqual(view["best_moves"], 7)
        self.assertEqual(view["best_time"], 2)
        self.assertIs(view["new_best"], True)
        self.assertIs(view["new_best_moves"], True)
        self.assertIs(view["new_best_time"], False)
        self.assertIs(view["last_event"]["new_best_moves"], True)
        self.assertIs(view["last_event"]["new_best_time"], False)
        self.assertIn("刷新了「轻松」最佳步数 7 步", turn.facts)

    def test_minimum_recorded_time_is_one_second(self):
        game, clock, data = make_game("easy")
        turn, _ = play_win(game, data, "easy", clock, elapsed=0.0)
        view = game.public(data)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["best_time"], 1)
        self.assertIs(view["new_best_time"], True)
        self.assertEqual(view["last_event"]["elapsed"], 0)
        self.assertEqual(view["last_event"]["new_best_time"], True)
        self.assertIn("最佳用时 1 秒", turn.facts)

        clock.now = 2000.0
        second = game.restart({}, BoomRng(), view)
        play_win(game, second, "easy", clock, elapsed=0.9)
        after = game.public(second)
        self.assertEqual(after["elapsed"], 0)
        self.assertEqual(after["best_time"], 1)
        self.assertIs(after["new_best_time"], False)
        self.assertIs(after["new_best"], False)

    def test_best_time_truncates_fractions_and_requires_strict_improvement(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=7.9)
        self.assertEqual(game.public(data)["elapsed"], 7)
        self.assertEqual(game.public(data)["best_time"], 7)

        clock.now = 2000.0
        second = game.restart({}, BoomRng(), game.public(data))
        play_win(game, second, "easy", clock, elapsed=8.0)
        view = game.public(second)
        self.assertEqual((view["best_time"], view["new_best_time"]), (7, False))

        clock.now = 3000.0
        third = game.restart({}, BoomRng(), view)
        play_win(game, third, "easy", clock, elapsed=6.99)
        final = game.public(third)
        self.assertEqual(final["elapsed"], 6)
        self.assertEqual((final["best_time"], final["new_best_time"]), (6, True))

    def test_best_time_outside_range_is_not_recorded(self):
        game, clock, data = make_game("easy")
        turn, _ = play_win(game, data, "easy", clock, elapsed=MAX_BEST_TIME + 100.0)
        view = game.public(data)
        self.assertEqual(view["elapsed"], MAX_BEST_TIME + 100)
        self.assertIsNone(view["best_time"])
        self.assertEqual(view["best_moves"], 7)
        self.assertIs(view["new_best_time"], False)
        self.assertIs(view["new_best_moves"], True)
        self.assertIs(view["new_best"], True)
        self.assertNotIn("最佳用时", turn.facts)

    def test_bests_are_independent_per_level(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=5.0)
        view = game.public(data)
        self.assertEqual((view["best_moves"], view["best_time"]), (7, 5))

        clock.now = 2000.0
        classic_data = game.restart({}, BoomRng(), view)
        game.advance(classic_data, '{"action":"level","value":"classic"}', BoomRng())
        play_win(game, classic_data, "classic", clock, elapsed=7.0)
        view = game.public(classic_data)
        self.assertEqual((view["best_moves"], view["best_time"]), (15, 7))

        clock.now = 3000.0
        expert_data = game.restart({}, BoomRng(), view)
        game.advance(expert_data, '{"action":"level","value":"expert"}', BoomRng())
        play_win(game, expert_data, "expert", clock, elapsed=9.0)
        view = game.public(expert_data)
        self.assertEqual(view["difficulty"], "expert")
        self.assertEqual((view["best_moves"], view["best_time"]), (31, 9))
        self.assertEqual(view["best_moves_all"], {"easy": 7, "classic": 15, "expert": 31})
        self.assertEqual(view["best_times"], {"easy": 5, "classic": 7, "expert": 9})
        entries = {item["id"]: (item["best_moves"], item["best_time"]) for item in view["difficulties"]}
        self.assertEqual(entries, {"easy": (7, 5), "classic": (15, 7), "expert": (31, 9)})

        restored = game.restart({}, BoomRng(), view)
        restored_view = game.public(restored)
        self.assertEqual(restored_view["difficulty"], "expert")
        self.assertEqual(restored_view["best_moves_all"], view["best_moves_all"])
        self.assertEqual(restored_view["best_times"], view["best_times"])
        game.advance(restored, '{"action":"level","value":"easy"}', BoomRng())
        easy_view = game.public(restored)
        self.assertEqual((easy_view["best_moves"], easy_view["best_time"]), (7, 5))

    def test_non_winning_actions_never_write_records(self):
        data = self.data_for("easy")
        self.move(0, 2, data)
        self.game.hint(data)
        self.advance('{"action":"undo"}', data)
        self.game.advance(data, '{"action":"reset"}', self.rng)
        self.game.advance(data, move_json(0, 2), self.rng)
        self.game.hint(data)
        self.game.advance(data, '{"action":"undo"}', self.rng)
        self.game.advance(data, '{"action":"reset"}', self.rng)
        self.game.advance(data, move_json(0, 2), self.rng)
        self.game.concede(data)
        view = self.game.public(data)
        self.assertEqual(view["best_moves_all"], NO_RECORDS)
        self.assertEqual(view["best_times"], NO_RECORDS)
        self.assertIsNone(view["best_moves"])
        self.assertIsNone(view["best_time"])

    def test_records_survive_later_non_winning_rounds(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=10.0)
        view = game.public(data)
        clock.now = 2000.0
        second = game.restart({}, BoomRng(), view)
        game.advance(second, move_json(0, 2), BoomRng())
        game.hint(second)
        game.advance(second, '{"action":"undo"}', BoomRng())
        game.advance(second, '{"action":"reset"}', BoomRng())
        after_reset = game.public(second)
        self.assertEqual(after_reset["best_moves_all"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(after_reset["best_times"], {"easy": 10, "classic": None, "expert": None})
        game.advance(second, move_json(0, 2), BoomRng())
        game.concede(second)
        after_stop = game.public(second)
        self.assertEqual(after_stop["best_moves_all"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(after_stop["best_times"], {"easy": 10, "classic": None, "expert": None})

    def test_invalid_stored_records_are_ignored_and_healed_on_win(self):
        data = self.data_for("classic")
        data["best_moves"] = {"easy": True, "classic": 14, "expert": 31}
        data["best_times"] = {"easy": 0, "classic": 5, "expert": 10 ** 9}
        view = self.game.public(data)
        self.assertEqual(view["best_moves_all"], {"easy": None, "classic": None, "expert": 31})
        self.assertEqual(view["best_times"], {"easy": None, "classic": 5, "expert": None})
        self.assertIsNone(view["best_moves"])
        self.assertEqual(view["best_time"], 5)

        self.clock.now = 1010.0
        turn = self.advance("x", data)  # no-op guard: invalid input does not touch records
        self.assertEqual(self.game.public(data)["best_moves_all"],
                         {"easy": None, "classic": None, "expert": 31})
        turn, _ = self.win(data, "classic", elapsed=10.0)
        healed = self.game.public(data)
        self.assertEqual(healed["best_moves"], 15)
        self.assertEqual(healed["best_moves_all"], {"easy": None, "classic": 15, "expert": 31})
        self.assertEqual(healed["best_times"], {"easy": None, "classic": 5, "expert": None})
        self.assertIs(healed["new_best_moves"], True)
        self.assertIs(healed["new_best_time"], False)

    def test_impossible_low_move_count_is_not_recorded_as_best(self):
        pegs = [[1], [], [3, 2]]
        data = self.data_for("easy", pegs=pegs, status="playing", moves=0, started_at=1000.0)
        self.assertTrue(self.game._data_ok(data))
        turn = self.game.advance(data, move_json(0, 2), self.rng)
        self.assertTrue(turn.finished)
        view = self.game.public(data)
        self.assertEqual(view["moves"], 1)
        self.assertIsNone(view["best_moves"])
        self.assertIs(view["new_best_moves"], False)
        self.assertIs(view["new_best_time"], True)
        self.assertEqual(view["best_time"], 1)
        self.assertIs(view["new_best"], True)

    def test_new_best_flags_are_false_before_a_win(self):
        self.assertIs(self.view()["new_best"], False)
        self.move(0, 2)
        self.game.hint(self.data)
        view = self.view()
        self.assertIs(view["new_best"], False)
        self.assertIs(view["new_best_moves"], False)
        self.assertIs(view["new_best_time"], False)
        self.assertNotIn("new_best", self.data["last_event"])


# --------------------------------------------------------------------------- restart
class RestartTests(HanoiTestBase):
    def restart_view(self, previous):
        fresh = self.game.restart({}, self.rng, previous)
        return fresh, self.game.public(fresh)

    def assert_restarted(self, previous, difficulty, moves_map, times_map):
        fresh, view = self.restart_view(previous)
        self.assertEqual(view["difficulty"], difficulty)
        self.assertEqual(view["discs"], LEVEL_DISCS[difficulty])
        self.assertEqual(view["pegs"], initial_pegs(LEVEL_DISCS[difficulty]))
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["status"], "ready")
        self.assertIsNone(view["started_at"])
        self.assertEqual(view["elapsed"], 0)
        self.assertIsNone(view["hint"])
        self.assertIs(view["undo_available"], False)
        self.assertIs(view["finished"], False)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertEqual(fresh["event_seq"], 0)
        self.assertEqual(fresh["history"], [])
        self.assertEqual(view["best_moves_all"], moves_map)
        self.assertEqual(view["best_times"], times_map)
        self.assertEqual(view["best_moves"], moves_map[difficulty])
        self.assertEqual(view["best_time"], times_map[difficulty])
        return fresh, view

    def test_restart_without_previous_view_defaults_to_classic(self):
        bad = [None, {}, [], "x", 5, True, {"difficulty": None}, {"difficulty": 3},
               {"difficulty": "hard"}, {"difficulty": ["easy"]}, {"difficulty": {"id": "easy"}}]
        for previous in bad:
            with self.subTest(previous=repr(previous)):
                self.assert_restarted(previous, "classic", dict(NO_RECORDS), dict(NO_RECORDS))

    def test_restart_from_public_view_keeps_level_and_records(self):
        game, clock, data = make_game("expert")
        play_win(game, data, "expert", clock, elapsed=9.0)
        view = game.public(data)
        view_snapshot = copy.deepcopy(view)
        fresh = game.restart({"unused": True}, BoomRng(), view)
        after = game.public(fresh)
        self.assertEqual(view, view_snapshot)
        self.assertEqual(after["difficulty"], "expert")
        self.assertEqual(after["discs"], 5)
        self.assertEqual(after["pegs"], initial_pegs(5))
        self.assertEqual(after["status"], "ready")
        self.assertEqual(after["moves"], 0)
        self.assertIsNone(after["started_at"])
        self.assertEqual(after["best_moves_all"], {"easy": None, "classic": None, "expert": 31})
        self.assertEqual(after["best_times"], {"easy": None, "classic": None, "expert": 9})
        self.assertEqual((after["best_moves"], after["best_time"]), (31, 9))
        self.assertIs(after["new_best"], False)
        self.assertIsNone(after["hint"])
        self.assertIsNone(after["last_move"])
        self.assertEqual(after["last_event"], {"seq": 0, "type": "start"})

    def test_restart_defaults_from_a_fresh_public_view(self):
        fresh, view = self.assert_restarted(self.view(), "classic", dict(NO_RECORDS), dict(NO_RECORDS))
        self.assertEqual(view["pegs"], initial_pegs(4))

    def test_restart_reads_difficulties_list_first(self):
        previous = {
            "difficulty": "easy",
            "difficulties": [
                {"id": "easy", "best_moves": 7, "best_time": 4, "discs": 99, "name": "ignored"},
                {"id": "expert", "best_moves": 31, "best_time": 11},
                {"id": "bogus", "best_moves": 1, "best_time": 1},
                {"id": "classic", "best_moves": 14, "best_time": 0},
            ],
        }
        self.assert_restarted(previous, "easy",
                              {"easy": 7, "classic": None, "expert": 31},
                              {"easy": 4, "classic": None, "expert": 11})

    def test_restart_prefers_difficulties_over_maps(self):
        previous = {
            "difficulty": "easy",
            "difficulties": [{"id": "easy", "best_moves": 7, "best_time": 4}],
            "best_moves_all": {"easy": 50, "classic": 15},
            "best_times": {"easy": 50, "classic": 6},
        }
        self.assert_restarted(previous, "easy",
                              {"easy": 7, "classic": 15, "expert": None},
                              {"easy": 4, "classic": 6, "expert": None})

    def test_restart_reads_best_maps(self):
        previous = {
            "difficulty": "classic",
            "best_times": {"easy": 1, "classic": 86400, "expert": 86401, "nope": 5},
            "best_moves_all": {"easy": 7, "classic": 15, "expert": 30, "nope": 5},
            "best_moves": 14,
            "best_time": 5,
        }
        self.assert_restarted(previous, "classic",
                              {"easy": 7, "classic": 15, "expert": None},
                              {"easy": 1, "classic": 86400, "expert": None})

    def test_restart_scalar_fallback_uses_previous_level_only(self):
        cases = [
            ({"difficulty": "easy", "best_moves": 7, "best_time": 4}, "easy",
             {"easy": 7, "classic": None, "expert": None},
             {"easy": 4, "classic": None, "expert": None}),
            ({"difficulty": "classic", "best_moves": 7, "best_time": 4}, "classic",
             dict(NO_RECORDS), {"easy": None, "classic": 4, "expert": None}),
            ({"best_moves": 15, "best_time": 3}, "classic",
             {"easy": None, "classic": 15, "expert": None},
             {"easy": None, "classic": 3, "expert": None}),
            ({"difficulty": "expert", "best_moves": 30, "best_time": 1}, "expert",
             dict(NO_RECORDS), {"easy": None, "classic": None, "expert": 1}),
            ({"difficulty": "easy", "best_moves": 7, "best_time": 4,
              "best_moves_all": {"classic": 15}}, "easy",
             {"easy": 7, "classic": 15, "expert": None}, {"easy": 4, "classic": None, "expert": None}),
        ]
        for previous, difficulty, moves_map, times_map in cases:
            with self.subTest(previous=previous):
                self.assert_restarted(previous, difficulty, moves_map, times_map)

    def test_restart_rejects_wrong_types_and_out_of_range_records(self):
        bad_values = [True, False, 7.0, "7", None, [7], {"v": 7}, -1, 0, 100001, 10 ** 9]
        for value in bad_values:
            with self.subTest(scalar=repr(value)):
                self.assert_restarted({"difficulty": "easy", "best_moves": value,
                                       "best_time": value}, "easy",
                                      dict(NO_RECORDS), dict(NO_RECORDS))
        for value in (True, 7.0, "7", None, -1, 0, 100001):
            with self.subTest(mapped=repr(value)):
                previous = {"difficulty": "classic",
                            "best_moves_all": {"classic": value, "easy": 7},
                            "best_times": {"classic": value, "easy": 4}}
                self.assert_restarted(previous, "classic",
                                      {"easy": 7, "classic": None, "expert": None},
                                      {"easy": 4, "classic": None, "expert": None})
        for value in (True, 7.0, "31", None, -1, 0, 100001):
            with self.subTest(difficulty_entry=repr(value)):
                previous = {"difficulty": "expert",
                            "difficulties": [{"id": "expert", "best_moves": value, "best_time": value}]}
                self.assert_restarted(previous, "expert", dict(NO_RECORDS), dict(NO_RECORDS))
        for bad in (1, "easy", [], None, True, 7, [None], ["easy"], [{"id": 3}], [{"id": "bogus"}]):
            with self.subTest(shape=repr(bad)):
                previous = {"difficulty": "easy", "difficulties": bad,
                            "best_moves_all": bad, "best_times": bad}
                self.assert_restarted(previous, "easy", dict(NO_RECORDS), dict(NO_RECORDS))

    def test_restart_enforces_the_minimum_moves_of_each_level(self):
        cases = [
            ({"difficulty": "easy", "best_moves": 6, "best_time": 1}, dict(NO_RECORDS)),
            ({"difficulty": "easy", "best_moves": 7, "best_time": 1},
             {"easy": 7, "classic": None, "expert": None}),
            ({"difficulty": "classic", "best_moves": 14}, dict(NO_RECORDS)),
            ({"difficulty": "classic", "best_moves": 15},
             {"easy": None, "classic": 15, "expert": None}),
            ({"difficulty": "expert", "best_moves": 30}, dict(NO_RECORDS)),
            ({"difficulty": "expert", "best_moves": 31},
             {"easy": None, "classic": None, "expert": 31}),
            ({"difficulty": "expert", "best_moves_all": {"easy": 6, "classic": 14, "expert": 30}},
             dict(NO_RECORDS)),
            ({"difficulty": "expert", "best_moves_all": {"easy": 7, "classic": 15, "expert": 31}},
             {"easy": 7, "classic": 15, "expert": 31}),
        ]
        for previous, expected_moves in cases:
            with self.subTest(previous=previous):
                _, view = self.restart_view(previous)
                self.assertEqual(view["best_moves_all"], expected_moves)

    def test_restart_accepts_range_boundaries(self):
        previous = {"difficulty": "easy",
                    "best_moves": MAX_BEST_MOVES,
                    "best_time": MAX_BEST_TIME}
        self.assert_restarted(previous, "easy",
                              {"easy": MAX_BEST_MOVES, "classic": None, "expert": None},
                              {"easy": MAX_BEST_TIME, "classic": None, "expert": None})
        previous = {"difficulty": "easy", "best_moves": MIN_BEST_MOVES, "best_time": MIN_BEST_TIME}
        self.assert_restarted(previous, "easy", dict(NO_RECORDS),
                              {"easy": MIN_BEST_TIME, "classic": None, "expert": None})
        previous = {"difficulty": "easy", "best_moves": MAX_BEST_MOVES + 1,
                    "best_time": MAX_BEST_TIME + 1}
        self.assert_restarted(previous, "easy", dict(NO_RECORDS), dict(NO_RECORDS))

    def test_restart_ignores_forged_state_fields(self):
        previous = {
            "difficulty": "easy",
            "best_moves": 7,
            "best_time": 4,
            "discs": 5,
            "pegs": [[], [], [5, 4, 3, 2, 1]],
            "moves": 99,
            "history": [{"pegs": [[5, 4, 3, 2, 1], [], []], "moves": 0}],
            "status": "won",
            "finished": True,
            "outcome": "puzzle_win",
            "started_at": 1.0,
            "ended_at": 2.0,
            "paused_at": 3.0,
            "elapsed": 123,
            "hint": {"from": 0, "to": 1, "disc": 1, "text": "forged"},
            "undo_available": True,
            "last_move": {"type": "win", "from": 0, "to": 2, "disc": 1},
            "last_event": {"seq": 99, "type": "win", "from": 0, "to": 2, "disc": 1},
            "event_seq": 99,
            "hint_count": 7,
            "new_best": True,
            "best_score": 100,
            "best_attempts": 2,
            "best_moves_by_difficulty": {"easy": 1},
            "solution": [0, 1, 2],
        }
        fresh, view = self.assert_restarted(previous, "easy",
                                            {"easy": 7, "classic": None, "expert": None},
                                            {"easy": 4, "classic": None, "expert": None})
        self.assertEqual(fresh["pegs"], initial_pegs(3))
        self.assertEqual(fresh["discs"], 3)
        self.assertEqual(fresh["moves"], 0)
        self.assertEqual(fresh["status"], "ready")
        self.assertIsNone(fresh["started_at"])
        self.assertIsNone(fresh["ended_at"])
        self.assertIsNone(fresh["paused_at"])
        self.assertIsNone(fresh["hint"])
        self.assertEqual(fresh["hint_count"], 0)
        self.assertEqual(fresh["event_seq"], 0)
        self.assertEqual(fresh["history"], [])
        self.assertIs(view["new_best"], False)

    def test_restart_does_not_mutate_previous_view(self):
        previous = {
            "difficulty": "expert",
            "best_times": {"easy": 1, "classic": 2, "expert": 3},
            "best_moves_all": {"easy": 7, "classic": 15, "expert": 31},
            "difficulties": [{"id": "easy", "best_moves": 7, "best_time": 1}],
            "pegs": [[], [], [5, 4, 3, 2, 1]],
            "history": [{"pegs": [[5, 4, 3, 2, 1], [], []], "moves": 0}],
            "hint": {"from": 0, "to": 1, "disc": 1, "text": "x"},
        }
        before = copy.deepcopy(previous)
        fresh = self.game.restart({}, BoomRng(), previous)
        self.assertEqual(previous, before)
        self.assertIsNot(fresh["best_moves"], previous["best_moves_all"])
        self.assertIsNot(fresh["best_times"], previous["best_times"])

    def test_restart_with_unknown_difficulty_keeps_valid_records(self):
        previous = {"difficulty": "nightmare",
                    "best_moves_all": {"easy": 7, "classic": 15, "expert": 31},
                    "best_times": {"easy": 1, "classic": 2, "expert": 3}}
        self.assert_restarted(previous, "classic",
                              {"easy": 7, "classic": 15, "expert": 31},
                              {"easy": 1, "classic": 2, "expert": 3})

    def test_restart_survives_a_state_whitelist_trimmed_best_view(self):
        # state.record_bests keeps only BEST_FIELDS; best_moves_all is not one of
        # them, so all-level records must still come back through difficulties
        # and best_times (plus the scalar best_moves/best_time of the last level).
        whitelist = ("difficulty", "best_score", "best_moves", "best_attempts", "best_time",
                     "best_times", "best_moves_by_difficulty", "difficulties")
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=5.0)
        clock.now = 2000.0
        data = game.restart({}, BoomRng(), game.public(data))
        game.advance(data, '{"action":"level","value":"classic"}', BoomRng())
        play_win(game, data, "classic", clock, elapsed=7.0)
        clock.now = 3000.0
        data = game.restart({}, BoomRng(), game.public(data))
        game.advance(data, '{"action":"level","value":"expert"}', BoomRng())
        play_win(game, data, "expert", clock, elapsed=9.0)
        view = game.public(data)
        trimmed = {key: copy.deepcopy(view[key]) for key in whitelist if key in view}
        self.assertNotIn("best_moves_all", trimmed)
        self.assertEqual(trimmed["difficulty"], "expert")
        fresh = game.restart({}, BoomRng(), trimmed)
        after = game.public(fresh)
        self.assertEqual(after["difficulty"], "expert")
        self.assertEqual(after["best_moves_all"], {"easy": 7, "classic": 15, "expert": 31})
        self.assertEqual(after["best_times"], {"easy": 5, "classic": 7, "expert": 9})
        self.assertEqual(after["difficulties"][0]["best_moves"], 7)
        game.advance(fresh, '{"action":"level","value":"easy"}', BoomRng())
        easy_view = game.public(fresh)
        self.assertEqual((easy_view["best_moves"], easy_view["best_time"]), (7, 5))

    def test_restart_roundtrip_is_stable(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=5.0)
        view = game.public(data)
        first = game.restart({}, BoomRng(), view)
        first_view = game.public(first)
        second = game.restart({}, BoomRng(), first_view)
        second_view = game.public(second)
        self.assertEqual(first_view, second_view)
        self.assertEqual(second_view["difficulty"], "easy")
        self.assertEqual(second_view["best_moves"], 7)
        self.assertEqual(second_view["best_time"], 5)


# --------------------------------------------------------------------------- public view
class PublicViewTests(HanoiTestBase):
    def test_public_exact_allowlist_at_every_stage(self):
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.move(0, 2)
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.game.hint(self.data)
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.game.on_pause(self.data, 1002.0)
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.game.on_resume(self.data, 1010.0)
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.advance('{"action":"undo"}')
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.advance('{"action":"reset"}')
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.advance('{"action":"level","value":"easy"}')
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.advance('{"action":"level","value":"classic"}')
        self.win(self.data, "classic", elapsed=6.0)
        self.assertEqual(set(self.view()), PUBLIC_KEYS)
        self.game.concede(self.data)
        self.assertEqual(set(self.view()), PUBLIC_KEYS)

    def test_public_never_contains_private_markers(self):
        self.move(0, 2)
        self.move(0, 1)
        self.game.hint(self.data)
        self.game.on_pause(self.data, 1004.0)
        view = self.view()
        text = json.dumps(view, ensure_ascii=False, allow_nan=False)
        for marker in ('"history"', '"hint_count"', '"event_seq"', '"paused_at"',
                       '"ended_at"', '"solution"', '"distances"', '"seed"', '"rng"'):
            self.assertNotIn(marker, text)
        for key in PRIVATE_KEYS:
            self.assertNotIn(key, view)

    def test_public_pegs_are_deep_copies(self):
        self.move(0, 2)
        self.move(0, 1)
        before_data = snapshot(self.data)
        first = self.view()
        first["pegs"][0].append(99)
        first["pegs"][1].clear()
        first["pegs"][2][0] = 0
        first["pegs"].append([0])
        self.assertEqual(self.data, before_data)
        self.assertEqual(self.view(), self.game.public(self.data))
        self.assertNotEqual(first, self.view())

    def test_public_difficulties_and_maps_are_deep_copies(self):
        data = self.data_for("easy")
        data["best_moves"]["easy"] = 7
        data["best_times"]["easy"] = 4
        view = self.view(data)
        saved = copy.deepcopy(view)
        view["difficulties"][0]["best_moves"] = 0
        view["difficulties"][0]["name"] = "hacked"
        view["best_moves_all"]["easy"] = 1
        view["best_times"]["classic"] = 2
        view["peg_names"].append("D")
        self.assertEqual(data["best_moves"], {"easy": 7, "classic": None, "expert": None})
        self.assertEqual(data["best_times"], {"easy": 4, "classic": None, "expert": None})
        self.assertEqual(data["difficulty"], "easy")
        self.assertEqual(self.view(data), saved)

    def test_public_hint_event_and_last_move_are_deep_copies(self):
        self.move(0, 2)
        view = self.view()
        self.assertEqual(set(view["last_move"]), {"type", "from", "to", "disc"})
        view["last_move"]["from"] = 2
        view["last_move"]["disc"] = 99
        view["last_event"]["to"] = 0
        self.assertEqual(self.data["last_event"],
                         {"seq": 1, "type": "move", "from": 0, "to": 2, "disc": 1})
        self.assertEqual(self.view()["last_move"],
                         {"type": "move", "from": 0, "to": 2, "disc": 1})

        self.game.hint(self.data)
        view = self.view()
        stored_hint = snapshot(self.data["hint"])
        stored_event = snapshot(self.data["last_event"])
        view["hint"]["from"] = 2
        view["hint"]["text"] = "forged"
        view["last_event"]["disc"] = 4
        self.assertEqual(self.data["hint"], stored_hint)
        self.assertEqual(self.data["last_event"], stored_event)
        self.assertEqual(self.view()["hint"]["text"], stored_hint["text"])

    def test_public_does_not_mutate_state(self):
        self.move(0, 2)
        self.move(0, 1)
        self.game.hint(self.data)
        before = snapshot(self.data)
        for _ in range(3):
            self.game.public(self.data)
            self.game.public(self.data, "ai")
        self.assertEqual(self.data, before)

    def test_public_playing_shape(self):
        self.clock.now = 1000.0
        self.move(0, 2)
        self.clock.now = 1006.0
        view = self.view()
        self.assertEqual(view["status"], "playing")
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")
        self.assertEqual(view["moves"], 1)
        self.assertEqual(view["elapsed"], 6)
        self.assertEqual(view["started_at"], 1000.0)
        self.assertIs(type(view["started_at"]), float)
        self.assertEqual(view["pegs"], [[4, 3, 2], [], [1]])
        self.assertEqual(view["progress"], 1)
        self.assertEqual(view["settled"], 0)
        self.assertIs(view["undo_available"], True)
        self.assertEqual(view["last_event"],
                         {"seq": 1, "type": "move", "from": 0, "to": 2, "disc": 1})
        self.assertEqual(view["last_move"],
                         {"type": "move", "from": 0, "to": 2, "disc": 1})
        self.assertIs(view["new_best"], False)
        self.assertIsNone(view["best_moves"])
        self.assertIsNone(view["best_time"])
        self.assertIsNone(view["hint"])

    def test_public_won_and_stopped_shapes(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=5.0)
        won = self.game.public(data)
        self.assertEqual(won["status"], "won")
        self.assertIs(won["finished"], True)
        self.assertEqual(won["outcome"], "puzzle_win")
        self.assertEqual(won["progress"], 3)
        self.assertEqual(won["settled"], 3)
        self.assertEqual(won["moves"], 7)
        self.assertEqual(won["min_moves"], 7)
        self.assertEqual(won["best_moves"], 7)
        self.assertEqual(won["best_time"], 5)
        self.assertIs(won["undo_available"], False)
        self.assertIs(won["new_best"], True)
        self.assertEqual(won["last_event"]["type"], "win")

        game, clock, stopped = make_game("easy")
        game.advance(stopped, move_json(0, 2), BoomRng())
        clock.now = 1003.0
        game.hint(stopped)
        game.concede(stopped)
        view = game.public(stopped)
        self.assertEqual(view["status"], "stopped")
        self.assertIs(view["finished"], True)
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["elapsed"], 3)
        self.assertEqual(view["moves"], 1)
        self.assertIs(view["undo_available"], False)
        self.assertIsNone(view["hint"])
        self.assertIs(view["new_best"], False)
        self.assertIsNone(view["best_moves"])
        self.assertIsNone(view["best_time"])
        self.assertEqual(view["last_event"], {"seq": 4, "type": "stopped"})
        self.assertIsNone(view["last_move"])

    def test_public_elapsed_with_pause_and_resume(self):
        self.move(0, 2)
        self.clock.now = 1010.0
        self.assertEqual(self.view()["elapsed"], 10)
        self.game.on_pause(self.data, 1010.0)
        self.clock.now = 1500.0
        elapsed_paused = self.view()["elapsed"]
        self.assertEqual(elapsed_paused, 10)
        self.assertEqual(self.view()["started_at"], 1000.0)
        self.game.on_resume(self.data, 1500.0)
        self.assertEqual(self.view()["elapsed"], 10)
        self.assertEqual(self.view()["started_at"], 1490.0)
        self.clock.now = 1503.0
        self.assertEqual(self.view()["elapsed"], 13)

    def test_public_undo_available_conditions(self):
        data = self.data_for("easy")
        self.assertIs(self.game.public(data)["undo_available"], False)
        self.game.advance(data, move_json(0, 2), self.rng)
        self.assertIs(self.game.public(data)["undo_available"], True)
        self.game.hint(data)
        self.assertIs(self.game.public(data)["undo_available"], True)

        cases = []
        no_history = copy.deepcopy(data)
        no_history["history"] = []
        cases.append(no_history)
        bad_top = copy.deepcopy(data)
        bad_top["history"] = [{"pegs": "bad", "moves": 0}]
        cases.append(bad_top)
        bad_len = copy.deepcopy(data)
        bad_len["history"] = copy.deepcopy(data["history"]) * (UNDO_LIMIT + 1)
        cases.append(bad_len)
        ready_with_history = copy.deepcopy(data)
        ready_with_history["status"] = "ready"
        cases.append(ready_with_history)
        not_list = copy.deepcopy(data)
        not_list["history"] = "bad"
        cases.append(not_list)
        for case in cases:
            with self.subTest(case=list(case)[:5], history_type=type(case.get("history")).__name__,
                              status=case.get("status")):
                view = self.game.public(case)
                self.assertIs(view["undo_available"], False)

        stopped = copy.deepcopy(data)
        stopped["status"] = "stopped"
        self.assertIs(self.game.public(stopped)["undo_available"], False)

        game, clock, fresh = make_game("easy")
        game.advance(fresh, move_json(0, 2), BoomRng())
        game.advance(fresh, '{"action":"undo"}', BoomRng())
        self.assertIs(game.public(fresh)["undo_available"], False)
        game.advance(fresh, '{"action":"reset"}', BoomRng())
        self.assertIs(game.public(fresh)["undo_available"], False)

    def test_public_sanitises_events(self):
        data = self.data_for("easy")
        data["last_event"] = {
            "seq": 3, "type": "move", "from": 0, "to": 2, "disc": 1,
            "text": "secret", "pegs": [[3, 2, 1], [], []],
            "history": [{"pegs": [[3, 2, 1], [], []], "moves": 0}],
            "difficulty": "easy", "solution": [0, 1, 2], "random": 0.5,
            "new_best": "yes", "moves": "1", "elapsed": -1,
        }
        view = self.game.public(data)
        self.assertEqual(view["last_event"],
                         {"seq": 3, "type": "move", "from": 0, "to": 2, "disc": 1})
        self.assertEqual(view["last_move"],
                         {"type": "move", "from": 0, "to": 2, "disc": 1})
        self.assertNotIn("secret", json.dumps(view, ensure_ascii=False))

        data["last_event"] = {"seq": -4, "type": "bogus", "from": 0, "to": 1, "disc": 1}
        view = self.game.public(data)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertIsNone(view["last_move"])

        data["last_event"] = {"seq": 4, "type": "hint", "from": 0, "to": 1, "disc": 1,
                             "text": "no", "extra": 1}
        view = self.game.public(data)
        self.assertEqual(view["last_event"],
                         {"seq": 4, "type": "hint", "from": 0, "to": 1, "disc": 1})
        self.assertIsNone(view["last_move"])

        data["last_event"] = {"seq": 5, "type": "level", "difficulty": "expert",
                             "discs": 99, "from": 0, "to": 1, "disc": 1}
        view = self.game.public(data)
        self.assertEqual(view["last_event"],
                         {"seq": 5, "type": "level", "difficulty": "expert", "discs": 5})

        data["last_event"] = {"seq": 6, "type": "win", "from": 0, "to": 2, "disc": 1,
                             "new_best": True, "new_best_moves": False, "new_best_time": True,
                             "moves": 7, "elapsed": 5}
        view = self.game.public(data)
        self.assertEqual(view["last_event"]["new_best"], True)
        self.assertEqual(view["last_event"]["new_best_moves"], False)
        self.assertEqual(view["last_event"]["moves"], 7)
        self.assertEqual(view["last_event"]["elapsed"], 5)
        self.assertEqual(view["last_move"],
                         {"type": "win", "from": 0, "to": 2, "disc": 1})

    def test_public_sanitises_hints(self):
        data = self.data_for("easy")
        data["hint"] = {"from": 0, "to": 1, "disc": 1, "text": "把 1 号盘从 A 柱移到 B 柱",
                        "path": [1, 2, 3], "from_name": "X", "kind": "optimal"}
        view = self.game.public(data)
        self.assertEqual(view["hint"], {
            "from": 0, "to": 1, "from_name": "A", "to_name": "B",
            "disc": 1, "kind": "optimal", "text": "把 1 号盘从 A 柱移到 B 柱",
        })
        self.assertEqual(set(view["hint"]), HINT_KEYS)
        self.assertNotIn("path", json.dumps(view, ensure_ascii=False))

        for bad in (
            None, "hint", [], {}, {"from": 0, "to": 1, "disc": 1},
            {"from": 0, "to": 0, "disc": 1, "text": "x"},
            {"from": 0, "to": 1, "disc": 0, "text": "x"},
            {"from": 0, "to": 1, "disc": 1, "text": ""},
            {"from": 0, "to": 1, "disc": 1, "text": 123},
            {"from": 0, "to": 1, "disc": 1, "text": "x" * 300},
            {"from": 3, "to": 1, "disc": 1, "text": "x"},
            {"from": 0, "to": 1, "disc": 9, "text": "x"},
            {"from": 0, "to": 1, "disc": 1, "text": "x", "kind": 7},
        ):
            with self.subTest(bad=repr(bad)[:60]):
                data["hint"] = bad
                view = self.game.public(data)
                if bad == {"from": 0, "to": 1, "disc": 1, "text": "x", "kind": 7}:
                    self.assertEqual(view["hint"]["kind"], "optimal")
                else:
                    self.assertIsNone(view["hint"])
                json.dumps(view, ensure_ascii=False, allow_nan=False)

    def test_public_falls_back_for_bad_pegs_and_scalars(self):
        data = self.data_for("easy")
        data["pegs"] = [[1, 3], [], [2]]
        view = self.game.public(data)
        self.assertEqual(view["pegs"], initial_pegs(3))
        self.assertEqual(view["progress"], 0)
        data["pegs"] = [[True, 2, 1], [], []]
        self.assertEqual(self.game.public(data)["pegs"], initial_pegs(3))
        data["pegs"] = [[3, 2, 1], [], []]
        data["moves"] = -5
        data["status"] = "bogus"
        data["difficulty"] = "nightmare"
        view = self.game.public(data)
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["status"], "ready")
        self.assertEqual(view["difficulty"], "classic")
        self.assertEqual(view["discs"], 4)
        self.assertEqual(view["pegs"], initial_pegs(4))
        data["status"] = "playing"
        data["moves"] = True
        self.assertEqual(self.game.public(data)["moves"], 0)
        data["moves"] = 3.0
        self.assertEqual(self.game.public(data)["moves"], 0)
        data["best_moves"] = {"classic": 15, "easy": "7"}
        data["best_times"] = {"classic": 5, "easy": True}
        view = self.game.public(data)
        self.assertEqual(view["best_moves_all"], {"easy": None, "classic": 15, "expert": None})
        self.assertEqual(view["best_times"], {"easy": None, "classic": 5, "expert": None})

    def test_public_on_totally_broken_data_never_raises(self):
        junk = [None, [], "x", 5, True, {}, {"pegs": []}, {"pegs": "bad"},
                {"difficulty": "easy", "discs": 3, "pegs": "x"},
                {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []]}]
        for item in junk:
            with self.subTest(item=repr(item)[:60]):
                view = self.game.public(item)
                self.assertEqual(set(view), PUBLIC_KEYS)
                self.assertIn(view["difficulty"], DIFFICULTY_IDS)
                self.assertEqual(len(view["pegs"]), 3)
                self.assertEqual(view["min_moves"],
                                 min_moves_for(view["difficulty"]))
                json.dumps(view, ensure_ascii=False, allow_nan=False)
        view = self.game.public({"difficulty": "easy", "discs": 3, "pegs": "x"})
        self.assertEqual(view["pegs"], initial_pegs(3))
        self.assertEqual(view["discs"], 3)
        self.assertEqual(view["status"], "ready")
        self.assertIs(view["finished"], False)
        self.assertEqual(view["outcome"], "")

    def test_public_types_are_plain_and_strict(self):
        self.move(0, 2)
        self.clock.now = 1003.0
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=4.0)
        for view in (self.view(), self.game.public(data)):
            for key in ("discs", "moves", "min_moves", "elapsed", "progress", "settled"):
                self.assertIs(type(view[key]), int, key)
            for key in ("finished", "undo_available", "new_best", "new_best_moves", "new_best_time"):
                self.assertIs(type(view[key]), bool, key)
            for key in ("best_moves", "best_time"):
                self.assertTrue(view[key] is None or type(view[key]) is int, key)
            for peg in view["pegs"]:
                self.assertTrue(all(type(disc) is int for disc in peg))
            self.assertTrue(view["started_at"] is None or type(view["started_at"]) is float)
            self.assertTrue(all(type(entry["best_moves"]) is int or entry["best_moves"] is None
                                for entry in view["difficulties"]))
            json.dumps(view, ensure_ascii=False, allow_nan=False)

    def test_public_survives_json_roundtrip_and_can_continue(self):
        self.move(0, 2)
        self.move(0, 1)
        self.game.hint(self.data)
        before_view = self.view()
        reloaded = json.loads(json.dumps(self.data, ensure_ascii=False, allow_nan=False))
        self.assertEqual(self.game.public(reloaded), before_view)
        hint = before_view["hint"]
        turn = self.game.advance(reloaded, move_json(hint["from"], hint["to"]), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(reloaded["moves"], 3)
        self.assertIsNone(reloaded["hint"])
        self.assertEqual(self.game.public(reloaded)["last_event"]["type"], "move")

    def test_public_viewer_argument_is_ignored(self):
        self.move(0, 2)
        self.assertEqual(self.game.public(self.data, "human"), self.game.public(self.data, "ai"))

    def test_public_stays_small_with_full_history_and_hint(self):
        data = self.data_for("easy")
        self.game.advance(data, move_json(0, 1), self.rng)
        for step in range(UNDO_LIMIT + 20):
            source, target = (1, 0) if step % 2 == 0 else (0, 1)
            self.game.advance(data, move_json(source, target), self.rng)
        self.assertEqual(len(data["history"]), UNDO_LIMIT)
        self.game.hint(data)
        view = self.game.public(data)
        compact = json.dumps(view, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":"))
        self.assertLess(len(compact.encode("utf-8")), 4096)
        self.assertEqual(set(view), PUBLIC_KEYS)
        self.assertNotIn("history", view)
        # The saved private state stays modest as well (only the last 200 snapshots).
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        self.assertLess(len(raw.encode("utf-8")), 64 * 1024)


# --------------------------------------------------------------------------- concede
class ConcedeTests(HanoiTestBase):
    def test_concede_from_ready(self):
        turn = self.game.concede(self.data)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(turn.feeling, "relaxed")
        self.assertTrue(turn.generated)
        self.assertIn("先收在这里", turn.facts)
        self.assertEqual(self.data["status"], "stopped")
        self.assertIsNone(self.data["started_at"])
        self.assertIsNone(self.data["ended_at"])
        self.assertEqual(self.data["last_event"], {"seq": 1, "type": "stopped"})
        view = self.view()
        self.assertIs(view["finished"], True)
        self.assertEqual(view["outcome"], "stopped")
        self.assertIs(view["undo_available"], False)
        self.assertEqual(view["moves"], 0)
        self.assertEqual(view["elapsed"], 0)
        self.assertEqual(view["progress"], 0)
        self.assertEqual(view["best_moves_all"], NO_RECORDS)
        self.assertEqual(view["best_times"], NO_RECORDS)

    def test_concede_mid_game_freezes_time_and_keeps_progress(self):
        data = self.data_for("easy")
        self.play(data, [(0, 1), (0, 2), (1, 2)])
        self.assertEqual(data["pegs"], [[3], [], [2, 1]])
        self.clock.now = 1007.0
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["ended_at"], 1007.0)
        self.assertEqual(data["last_event"], {"seq": 5, "type": "stopped"})
        view = self.game.public(data)
        self.assertEqual(view["elapsed"], 7)
        self.assertEqual(view["moves"], 3)
        self.assertEqual(view["progress"], 2)
        self.assertEqual(view["settled"], 0)
        self.assertEqual(view["best_moves_all"], NO_RECORDS)
        self.assertEqual(view["best_times"], NO_RECORDS)
        self.assertEqual(view["best_moves"], None)
        self.assertEqual(view["best_time"], None)
        self.assertIn("已走 3 步", turn.facts)
        self.assertIn("用时 7 秒", turn.facts)
        self.assertIn("C 柱 2/3", turn.facts)
        self.clock.now = 3000.0
        self.assertEqual(self.game.public(data)["elapsed"], 7)

    def test_concede_never_writes_best_even_one_move_short(self):
        data = self.data_for("easy")
        self.play(data, optimal_sequence(3)[:6])
        self.assertEqual(data["pegs"], [[1], [], [3, 2]])
        self.clock.now = 1012.0
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        view = self.game.public(data)
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertEqual(view["best_moves_all"], NO_RECORDS)
        self.assertEqual(view["best_times"], NO_RECORDS)
        self.assertIs(view["finished"], True)

    def test_concede_is_idempotent(self):
        self.move(0, 2)
        self.game.concede(self.data)
        before = snapshot(self.data)
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("先收在这里", turn.facts)
        self.assertEqual(self.data, before)

    def test_concede_after_win_keeps_puzzle_win(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=3.0)
        before = snapshot(data)
        turn = self.game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data, before)
        view = self.game.public(data)
        self.assertEqual(view["status"], "won")
        self.assertEqual(view["outcome"], "puzzle_win")

    def test_concede_clears_hint(self):
        self.move(0, 2)
        self.game.hint(self.data)
        self.assertIsNotNone(self.data["hint"])
        self.game.concede(self.data)
        self.assertIsNone(self.data["hint"])
        self.assertIsNone(self.view()["hint"])

    def test_concede_on_broken_states_is_safe(self):
        for junk in (None, [], "x", 5, True):
            with self.subTest(junk=repr(junk)):
                turn = self.game.concede(junk)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "stopped")
                self.assertTrue(turn.facts)
        bad_dicts = [
            {}, {"pegs": "bad"},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 1, 2], [], []], "status": "playing"},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": -1},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0, "history": ["bad"]},
        ]
        for bad in bad_dicts:
            with self.subTest(bad=repr(bad)[:70]):
                before = snapshot(bad)
                turn = self.game.concede(bad)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "stopped")
                self.assertIn("不完整", turn.facts)
                self.assertEqual(bad, before)

    def test_actions_after_concede_are_rejected(self):
        self.move(0, 2)
        self.game.concede(self.data)
        before = snapshot(self.data)
        for payload in (
            move_json(0, 1), move_json(0, 2), '{"action":"undo"}', '{"action":"reset"}',
            '{"action":"level","value":"easy"}', '{"action":"level","value":"classic"}', "{",
        ):
            with self.subTest(payload=payload):
                turn = self.game.advance(self.data, payload, self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.facts)
                self.assertFalse(turn.finished)
                self.assertEqual(self.data, before)
        hint_turn = self.game.hint(self.data)
        self.assertIn("收起来", hint_turn.facts)
        self.assertEqual(self.data, before)
        view = self.view()
        self.assertEqual(view["status"], "stopped")
        self.assertEqual(view["outcome"], "stopped")
        self.assertIs(view["finished"], True)

    def test_concede_while_paused(self):
        self.move(0, 2)
        self.clock.now = 1004.0
        self.game.on_pause(self.data, 1004.0)
        self.clock.now = 1200.0
        turn = self.game.concede(self.data)
        self.assertTrue(turn.finished)
        self.assertEqual(self.data["ended_at"], 1200.0)
        self.assertEqual(self.view()["elapsed"], 4)
        self.assertEqual(self.data["status"], "stopped")


# --------------------------------------------------------------------------- describe_action
class DescribeActionTests(HanoiTestBase):
    def test_describe_initial_legal_and_illegal_moves(self):
        self.assertEqual(self.game.describe_action(self.data, move_json(0, 2)),
                         "把 1 号盘从 A 柱移到 C 柱")
        self.assertEqual(self.game.describe_action(self.data, '{"from":0,"to":1}'),
                         "把 1 号盘从 A 柱移到 B 柱")
        self.assertIn("同一根 A 柱", self.game.describe_action(self.data, move_json(0, 0)))
        self.assertIn("空的 B 柱", self.game.describe_action(self.data, move_json(1, 2)))
        self.assertIn("空的 B 柱", self.game.describe_action(self.data, move_json(1, 0)))
        self.assertIn("无效", self.game.describe_action(self.data, "{"))
        self.assertIn("无效", self.game.describe_action(self.data, move_json(0, 3)))

        self.move(0, 2)
        self.assertEqual(self.game.describe_action(self.data, move_json(0, 1)),
                         "把 2 号盘从 A 柱移到 B 柱")
        text = self.game.describe_action(self.data, move_json(0, 2))
        self.assertIn("2 号盘", text)
        self.assertIn("大压小", text)
        self.assertIn("没有生效", text)

    def test_describe_level_actions(self):
        self.assertEqual(self.game.describe_action(self.data, '{"action":"level","value":"easy"}'),
                         "切换到「轻松」3 盘难度")
        self.assertIn("确认继续使用", self.game.describe_action(
            self.data, '{"action":"level","value":"classic"}'))
        self.move(0, 2)
        self.assertIn("锁定", self.game.describe_action(
            self.data, '{"action":"level","value":"easy"}'))
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=3.0)
        self.assertIn("锁定", self.game.describe_action(
            data, '{"action":"level","value":"classic"}'))

    def test_describe_undo_and_reset_actions(self):
        self.assertIn("没有可撤销", self.game.describe_action(self.data, '{"action":"undo"}'))
        self.assertEqual(self.game.describe_action(self.data, '{"action":"reset"}'),
                         "重置当前难度（回到初始盘面）")
        self.move(0, 2)
        self.assertEqual(self.game.describe_action(self.data, '{"action":"undo"}'), "撤销上一步")
        self.game.concede(self.data)
        self.assertIn("结束后撤销", self.game.describe_action(self.data, '{"action":"undo"}'))
        self.assertIn("结束后重置", self.game.describe_action(self.data, '{"action":"reset"}'))

    def test_describe_move_after_terminal_is_marked_ignored(self):
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=3.0)
        text = self.game.describe_action(data, move_json(0, 1))
        self.assertIn("结束后", text)
        self.assertIn("没有生效", text)
        text = self.game.describe_action(data, move_json(0, 0))
        self.assertIn("同一根", text)
        game, clock, stopped = make_game("easy")
        game.concede(stopped)
        self.assertIn("结束后", game.describe_action(stopped, move_json(0, 2)))

    def test_describe_handles_junk_data_without_raising(self):
        for junk in (None, [], "x", 5, True, {}, {"pegs": "bad"}):
            with self.subTest(junk=repr(junk)):
                self.assertIsInstance(self.game.describe_action(junk, move_json(0, 2)), str)
                self.assertIn("A 柱", self.game.describe_action(junk, move_json(0, 2)))
                self.assertIn("无效", self.game.describe_action(junk, "not json"))
                self.assertIn("同一根", self.game.describe_action(junk, move_json(1, 1)))
        data = {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []]}
        self.assertIn("空的 B 柱", self.game.describe_action(data, move_json(1, 0)))

    def test_describe_does_not_mutate_state(self):
        self.move(0, 2)
        before = snapshot(self.data)
        for payload in (move_json(0, 1), move_json(0, 2), move_json(0, 0), move_json(1, 2),
                        '{"action":"undo"}', '{"action":"reset"}',
                        '{"action":"level","value":"easy"}', "bad", "{}"):
            self.game.describe_action(self.data, payload)
        self.assertEqual(self.data, before)
        self.assertEqual(self.game.describe_action({}, move_json(0, 2)),
                         "尝试把圆盘从 A 柱移到 C 柱")


# --------------------------------------------------------------------------- scene_details
class SceneDetailsTests(HanoiTestBase):
    def test_scene_details_ready(self):
        details = self.game.scene_details(self.view())
        self.assertIsInstance(details, dict)
        self.assertEqual(details["game"], "汉诺塔")
        self.assertIn("「经典」4 盘", details["summary"])
        self.assertIn("最少 15 步", details["summary"])
        self.assertIn("尚未开始计时", details["summary"])
        self.assertIn("C 柱已有 0/4", details["summary"])
        self.assertEqual(details["progress"], "0/4")
        self.assertEqual(details["progress_count"], 0)
        self.assertEqual(details["settled"], 0)
        self.assertEqual(details["discs"], 4)
        self.assertEqual(details["difficulty"], "classic")
        self.assertEqual(details["difficulty_name"], "经典")
        self.assertEqual(details["moves"], 0)
        self.assertEqual(details["min_moves"], 15)
        self.assertEqual(details["elapsed"], 0)
        self.assertEqual(details["status"], "ready")
        self.assertEqual(details["outcome"], "")
        self.assertIsNone(details["best_moves"])
        self.assertIsNone(details["best_time"])
        self.assertIs(details["new_best"], False)
        self.assertEqual(details["last_action"], "尚未开始")
        self.assertEqual(details["hint"], "")
        json.dumps(details, ensure_ascii=False, allow_nan=False)

    def test_scene_details_playing_with_hint(self):
        data = self.data_for("easy")
        self.play(data, [(0, 1), (0, 2), (1, 2)])
        self.clock.now = 1004.0
        view = self.game.public(data)
        details = self.game.scene_details(view)
        self.assertIn("C 柱已有 2/3", details["summary"])
        self.assertIn("已走 3 步", details["summary"])
        self.assertIn("用时 4 秒", details["summary"])
        self.assertIn("最近动作：把 1 号盘从 B 柱移到 C 柱", details["summary"])
        self.assertEqual(details["progress"], "2/3")
        self.assertEqual(details["progress_count"], 2)
        self.assertEqual(details["settled"], 0)
        self.assertEqual(details["last_action"], "把 1 号盘从 B 柱移到 C 柱")
        self.assertEqual(details["moves"], 3)
        self.assertEqual(details["elapsed"], 4)
        self.assertEqual(details["status"], "playing")
        self.assertEqual(details["hint"], "")

        self.game.hint(data)
        hinted = self.game.public(data)
        details = self.game.scene_details(hinted)
        self.assertEqual(details["hint"], hinted["hint"]["text"])
        self.assertIn("提示：把", details["summary"])
        self.assertIn("最优", details["summary"])
        self.assertEqual(details["last_action"], "")
        self.assertNotIn("最近动作", details["summary"])
        self.assertEqual(details["moves"], 3)
        self.assertEqual(details["elapsed"], 4)
        self.assertEqual(details["progress"], "2/3")

    def test_scene_details_won_new_best_and_unrefreshed(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=5.0)
        details = game.scene_details(game.public(data))
        self.assertIn("挑战完成", details["summary"])
        self.assertIn("用时 5 秒", details["summary"])
        self.assertIn("7 步", details["summary"])
        self.assertIn("刷新了「轻松」最佳步数 7 步、最佳用时 5 秒", details["summary"])
        self.assertEqual(details["status"], "won")
        self.assertEqual(details["outcome"], "puzzle_win")
        self.assertEqual(details["best_moves"], 7)
        self.assertEqual(details["best_time"], 5)
        self.assertIs(details["new_best"], True)
        self.assertIs(details["new_best_moves"], True)
        self.assertIs(details["new_best_time"], True)
        self.assertEqual(details["progress"], "3/3")
        self.assertEqual(details["settled"], 3)
        self.assertEqual(details["hint"], "")

        clock.now = 2000.0
        second = game.restart({}, BoomRng(), game.public(data))
        play_win(game, second, "easy", clock, elapsed=8.0)
        details = game.scene_details(game.public(second))
        self.assertIn("挑战完成", details["summary"])
        self.assertIn("未刷新", details["summary"])
        self.assertIn("最佳步数 7 步、最佳用时 5 秒", details["summary"])
        self.assertIs(details["new_best"], False)
        self.assertEqual((details["best_moves"], details["best_time"]), (7, 5))
        json.dumps(details, ensure_ascii=False, allow_nan=False)

    def test_scene_details_stopped(self):
        data = self.data_for("easy")
        self.play(data, [(0, 1), (0, 2), (1, 2)])
        self.clock.now = 1007.0
        self.game.concede(data)
        details = self.game.scene_details(self.game.public(data))
        self.assertIn("已主动结束本局", details["summary"])
        self.assertIn("C 柱已有 2/3", details["summary"])
        self.assertIn("用时 7 秒", details["summary"])
        self.assertIn("已走 3 步", details["summary"])
        self.assertEqual(details["status"], "stopped")
        self.assertEqual(details["outcome"], "stopped")
        self.assertEqual(details["progress"], "2/3")
        self.assertEqual(details["progress_count"], 2)
        self.assertEqual(details["settled"], 0)
        self.assertEqual(details["last_action"], "主动结束了本局")
        self.assertEqual(details["hint"], "")
        self.assertIsNone(details["best_moves"])
        self.assertIsNone(details["best_time"])
        json.dumps(details, ensure_ascii=False, allow_nan=False)

    def test_scene_details_progress_and_settled_counts(self):
        cases = [
            ([[], [], [3, 2, 1]], 3, 3),
            ([[1], [], [3, 2]], 2, 2),
            ([[2, 1], [], [3]], 1, 1),
            ([[3], [], [2, 1]], 2, 0),
            ([[3, 2], [], [1]], 1, 0),
            ([[2, 1], [3], []], 0, 0),
        ]
        for pegs, expected_progress, expected_settled in cases:
            with self.subTest(pegs=pegs):
                data = self.data_for("easy", pegs=pegs)
                details = self.game.scene_details(self.game.public(data))
                self.assertEqual(details["progress_count"], expected_progress)
                self.assertEqual(details["progress"], f"{expected_progress}/3")
                self.assertEqual(details["settled"], expected_settled)
                self.assertIn(f"C 柱已有 {expected_progress}/3", details["summary"])

    def test_scene_details_best_fallbacks(self):
        view = self.view()
        details = self.game.scene_details(view)
        self.assertIsNone(details["best_moves"])
        self.assertIsNone(details["best_time"])
        crafted = {
            "difficulty": "easy", "pegs": initial_pegs(3), "moves": 0, "elapsed": 0,
            "status": "ready", "outcome": "",
            "best_moves": 999999, "best_time": 0,
            "difficulties": [{"id": "easy", "best_moves": 7, "best_time": 6}],
            "best_moves_all": {"easy": 7}, "best_times": {"easy": 6},
        }
        details = self.game.scene_details(crafted)
        self.assertEqual(details["best_moves"], 7)
        self.assertEqual(details["best_time"], 6)
        crafted["difficulties"] = []
        crafted["best_moves"] = None
        crafted["best_time"] = None
        details = self.game.scene_details(crafted)
        self.assertEqual(details["best_moves"], 7)
        self.assertEqual(details["best_time"], 6)

    def test_scene_details_junk_is_safe(self):
        for junk in (None, [], "x", 5, True):
            self.assertIsNone(self.game.scene_details(junk))
        for junk in ({}, {"pegs": "bad"}, {"difficulty": "nightmare"},
                     {"difficulty": "easy", "pegs": [[3, 2, 1], [], []],
                      "moves": "x", "elapsed": "y", "status": "odd", "outcome": 5,
                      "last_event": "bad", "hint": "bad"}):
            with self.subTest(junk=repr(junk)[:60]):
                details = self.game.scene_details(junk)
                self.assertIsInstance(details, dict)
                self.assertEqual(details["game"], "汉诺塔")
                self.assertIn(details["status"], STATUSES + ("unknown",))
                json.dumps(details, ensure_ascii=False, allow_nan=False)
        details = self.game.scene_details({})
        self.assertEqual(details["difficulty"], "classic")
        self.assertEqual(details["discs"], 4)
        self.assertEqual(details["progress"], "0/4")
        self.assertEqual(details["status"], "unknown")
        self.assertEqual(details["outcome"], "")
        self.assertEqual(details["moves"], 0)
        self.assertEqual(details["elapsed"], 0)
        self.assertEqual(details["last_action"], "")


# --------------------------------------------------------------------------- copy
class CopyTests(HanoiTestBase):
    def test_description_mentions_all_three_levels(self):
        text = HanoiGame.description
        for token in ("三档", "3 盘", "4 盘", "5 盘", "7 / 15 / 31", "A 柱", "C 柱",
                      "撤销", "重置", "BFS", "最佳"):
            self.assertIn(token, text)

    def test_opening_covers_current_level_and_rules(self):
        turn = self.game.opening(self.data)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        for token in ("「经典」", "4 个圆盘", "最少 15 步", "A 柱", "C 柱", "计时", "锁定",
                      "轻松 3 盘", "经典 4 盘", "挑战 5 盘", "1/2/3", "A/B/C", "更多"):
            self.assertIn(token, turn.facts)
        data = self.data_for("easy")
        easy_text = self.game.opening(data).facts
        self.assertIn("「轻松」", easy_text)
        self.assertIn("3 个圆盘", easy_text)
        self.assertIn("最少 7 步", easy_text)
        data = self.data_for("expert")
        expert_text = self.game.opening(data).facts
        self.assertIn("「挑战」", expert_text)
        self.assertIn("5 个圆盘", expert_text)
        self.assertIn("最少 31 步", expert_text)

    def test_opening_mentions_existing_best_records(self):
        game, clock, data = make_game("easy")
        play_win(game, data, "easy", clock, elapsed=5.0)
        fresh = game.restart({}, BoomRng(), game.public(data))
        text = game.opening(fresh).facts
        self.assertIn("7 步", text)
        self.assertIn("5 秒", text)
        self.assertIn("最佳纪录", text)
        self.assertIn("刷新", text)

    def test_opening_handles_junk_data(self):
        for junk in (None, [], "x", 5, {}):
            with self.subTest(junk=repr(junk)):
                turn = self.game.opening(junk)
                self.assertIn("「经典」", turn.facts)
                self.assertIn("4 个圆盘", turn.facts)

    def test_instructions_are_complete(self):
        for difficulty in DIFFICULTY_IDS:
            with self.subTest(difficulty=difficulty):
                data = self.data_for(difficulty)
                text = self.game.instructions(data)
                self.assertIsInstance(text, str)
                self.assertGreater(len(text), 1200)
                for token in (
                    "0=A 柱", "1=B 柱", "2=C 柱", "2^N-1", "easy", "classic", "expert",
                    "轻松 3 盘", "经典 4 盘", "挑战 5 盘", "最少 7 步", "最少 15 步",
                    "最少 31 步", f"「{LEVEL_NAMES[difficulty]}」{LEVEL_DISCS[difficulty]} 盘",
                    "action", "from", "to", "undo", "reset", "level", "started_at",
                    "on_pause", "on_resume", "elapsed", "best_moves", "best_time",
                    "restart", "previous_view", "puzzle_win", "stopped", "hint",
                    "BFS", "hint_count", "best_moves_all", "best_times",
                    "difficulties", "paused_at", "progress", "settled", "history",
                ):
                    self.assertIn(token, text)

    def test_instructions_for_junk_data_still_work(self):
        for junk in (None, [], "x", 5, {}):
            with self.subTest(junk=repr(junk)):
                text = self.game.instructions(junk)
                self.assertIn("「经典」4 盘", text)
                self.assertIn("最少 15 步", text)

    def test_turn_objects_are_generated_and_serialisable(self):
        for turn in (self.game.opening(self.data), self.game.hint(self.data),
                     self.game.advance(self.data, move_json(0, 0), self.rng),
                     self.game.advance(self.data, "{", self.rng)):
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.generated)
            self.assertIsInstance(turn.facts, str)
            self.assertTrue(turn.facts)
            json.dumps({"facts": turn.facts, "feeling": turn.feeling,
                        "finished": turn.finished, "outcome": turn.outcome}, ensure_ascii=False)


# --------------------------------------------------------------------------- corrupt state
class CorruptStateTests(HanoiTestBase):
    def test_advance_on_non_dict_data_never_raises(self):
        for junk in (None, [], "x", 5, True, 1.5, ["from", 0, "to", 2]):
            with self.subTest(junk=repr(junk)):
                turn = self.game.advance(junk, move_json(0, 2), self.rng)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertIn("不完整", turn.facts)
                self.assertIn("再来一局", turn.facts)

    def _broken_states(self):
        return [
            {},
            {"pegs": [[4, 3, 2], [], []]},
            {"difficulty": "easy", "discs": 4, "pegs": [[4, 3, 2, 1], [], []],
             "status": "ready", "moves": 0},
            {"difficulty": "nightmare", "discs": 4, "pegs": [[4, 3, 2, 1], [], []],
             "status": "ready", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "running", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": -1},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": True},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0, "started_at": "bad"},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0, "started_at": float("nan")},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 1, 2], [], []],
             "status": "ready", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 2], [], []],
             "status": "ready", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2], [], []],
             "status": "ready", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], []],
             "status": "ready", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], [], []],
             "status": "ready", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[True, 2, 1], [], []],
             "status": "ready", "moves": 0},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0, "history": "bad"},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0, "history": ["bad"]},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0,
             "history": [{"pegs": [[3, 2, 1], [], []], "moves": 0, "move": "bad"}]},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0,
             "history": [{"pegs": [[3, 2, 1], [], []], "moves": 0,
                          "move": {"from": 0, "to": 0, "disc": 1}}]},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0, "history": [{"pegs": [[3, 2, 1], [], []], "moves": -1}]},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "ready", "moves": 0,
             "history": [{"pegs": [[3, 2, 1], [], []], "moves": 0}] * (UNDO_LIMIT + 1)},
            {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
             "status": "won", "moves": 7, "ended_at": "bad"},
        ]

    def test_advance_on_broken_dicts_is_rejected_without_mutation(self):
        for bad in self._broken_states():
            with self.subTest(bad=repr(bad)[:80]):
                before = snapshot(bad)
                for payload in (move_json(0, 2), move_json(0, 1), '{"action":"undo"}',
                                '{"action":"reset"}', '{"action":"level","value":"easy"}'):
                    turn = self.game.advance(bad, payload, self.rng)
                    self.assertIsInstance(turn, Turn)
                    self.assertFalse(turn.finished)
                    self.assertIn("不完整", turn.facts)
                    self.assertEqual(bad, before)

    def test_hint_on_broken_states_is_safe(self):
        for bad in self._broken_states()[:12]:
            with self.subTest(bad=repr(bad)[:80]):
                before = snapshot(bad)
                turn = self.game.hint(bad)
                self.assertIsInstance(turn, Turn)
                self.assertFalse(turn.finished)
                self.assertIn("不完整", turn.facts)
                self.assertEqual(bad, before)

    def test_concede_on_broken_dicts_is_safe(self):
        for bad in self._broken_states()[:12]:
            with self.subTest(bad=repr(bad)[:80]):
                before = snapshot(bad)
                turn = self.game.concede(bad)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "stopped")
                self.assertIn("不完整", turn.facts)
                self.assertEqual(bad, before)

    def test_public_on_broken_dicts_is_safe(self):
        for bad in self._broken_states():
            with self.subTest(bad=repr(bad)[:80]):
                before = snapshot(bad)
                view = self.game.public(bad)
                self.assertEqual(set(view), PUBLIC_KEYS)
                self.assertEqual(len(view["pegs"]), 3)
                self.assertIs(view["finished"], isinstance(view["status"], str)
                              and view["status"] in {"won", "stopped"})
                json.dumps(view, ensure_ascii=False, allow_nan=False)
                self.assertEqual(bad, before)

    def test_corrupt_history_disables_undo_and_forces_restart(self):
        data = self.data_for("easy")
        self.game.advance(data, move_json(0, 2), self.rng)
        data["history"] = ["bad"]
        view = self.game.public(data)
        self.assertIs(view["undo_available"], False)
        self.assertEqual(view["pegs"], [[3, 2], [], [1]])
        before = snapshot(data)
        for payload in ('{"action":"undo"}', '{"action":"reset"}', move_json(0, 1)):
            turn = self.game.advance(data, payload, self.rng)
            self.assertIn("不完整", turn.facts)
            self.assertEqual(data, before)

    def test_partial_state_can_continue(self):
        minimal = {"difficulty": "easy", "discs": 3, "pegs": [[3, 2, 1], [], []],
                   "status": "ready", "moves": 0}
        self.assertTrue(self.game._data_ok(minimal))
        view = self.game.public(minimal)
        self.assertEqual(view["difficulty"], "easy")
        self.assertEqual(view["pegs"], initial_pegs(3))
        self.assertEqual(view["best_moves_all"], NO_RECORDS)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        turn = self.game.advance(minimal, move_json(0, 2), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(minimal["moves"], 1)
        self.assertEqual(minimal["started_at"], 1000.0)
        self.assertEqual(minimal["status"], "playing")
        self.assertEqual(minimal["history"][0]["moves"], 0)
        self.assertEqual(minimal["last_event"]["seq"], 1)
        self.assertEqual(self.game.public(minimal)["last_event"]["type"], "move")
        self.assertIsNotNone(self.game.hint(minimal).facts)
        self.assertIsNotNone(self.game.public(minimal)["hint"])
        undo = self.game.advance(minimal, '{"action":"undo"}', self.rng)
        self.assertFalse(undo.finished)
        self.assertEqual(minimal["pegs"], initial_pegs(3))
        self.assertEqual(minimal["moves"], 0)

        legacy = {"pegs": [[4, 3, 2, 1], [], []], "status": "ready", "moves": 0}
        self.assertTrue(self.game._data_ok(legacy))
        view = self.game.public(legacy)
        self.assertEqual(view["difficulty"], "classic")
        self.assertEqual(view["discs"], 4)
        self.assertFalse(self.game.advance(legacy, move_json(0, 2), self.rng).finished)
        self.assertEqual(legacy["difficulty"], "classic")
        self.assertEqual(legacy["discs"], 4)
        self.assertEqual(legacy["status"], "playing")

    def test_broken_peripheral_fields_do_not_block_play(self):
        data = self.data_for("easy")
        data["last_event"] = "broken"
        data["hint"] = {"bad": True}
        data["best_moves"] = "bad"
        data["best_times"] = [1, 2]
        data["new_best"] = "yes"
        data["hint_count"] = "lots"
        data["event_seq"] = "many"
        view = self.game.public(data)
        self.assertEqual(view["last_event"], {"seq": 0, "type": "start"})
        self.assertIsNone(view["hint"])
        self.assertEqual(view["best_moves_all"], NO_RECORDS)
        self.assertEqual(view["best_times"], NO_RECORDS)
        turn = self.game.advance(data, move_json(0, 2), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"], 1)
        self.assertEqual(data["status"], "playing")
        self.assertIsNone(data["hint"])
        self.assertEqual(data["last_event"]["type"], "move")
        self.assertEqual(data["last_event"]["seq"], 1)
        self.assertEqual(data["best_moves"], NO_RECORDS)
        self.assertIs(self.view(data)["new_best"], False)
        self.assertFalse(self.game.hint(data).finished)
        self.assertEqual(self.game.public(data)["hint"]["text"],
                         self.game.public(data)["hint"]["text"])
        undo = self.game.advance(data, '{"action":"undo"}', self.rng)
        self.assertFalse(undo.finished)
        self.assertEqual(data["moves"], 0)

    def test_large_counters_are_handled(self):
        data = self.data_for("easy")
        data["moves"] = 10 ** 9
        data["event_seq"] = 10 ** 9
        data["hint_count"] = 10 ** 9
        self.assertTrue(self.game._data_ok(data))
        self.game.hint(data)
        self.assertEqual(data["hint_count"], 10 ** 9 + 1)
        self.assertEqual(data["event_seq"], 10 ** 9 + 1)
        turn = self.game.advance(data, move_json(0, 2), self.rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data["moves"], 10 ** 9 + 1)
        self.assertEqual(data["event_seq"], 10 ** 9 + 2)
        view = self.game.public(data)
        self.assertEqual(view["moves"], 10 ** 9 + 1)
        json.dumps(view, ensure_ascii=False, allow_nan=False)

    def test_extra_keys_in_history_entries_are_tolerated(self):
        self.move(0, 2)
        self.data["history"][0]["note"] = "extra"
        self.data["history"][0]["pegs"] = [[4, 3, 2], [], [1]]
        self.data["history"][0]["moves"] = 0
        self.assertTrue(self.game._data_ok(self.data))
        turn = self.advance('{"action":"undo"}')
        self.assertFalse(turn.finished)
        self.assertEqual(self.data["pegs"], [[4, 3, 2], [], [1]])
        self.assertEqual(self.data["moves"], 0)


# --------------------------------------------------------------------------- serialization / seq
class SerializationTests(HanoiTestBase):
    @staticmethod
    def dump(value):
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return json.loads(text)

    def test_full_session_state_stays_json_safe(self):
        game, clock, data = make_game("classic")
        stages = []
        stages.append(self.dump(data))
        game.hint(data)
        stages.append(self.dump(data))
        game.advance(data, move_json(0, 2), BoomRng())
        clock.now = 1003.0
        stages.append(self.dump(data))
        game.hint(data)
        stages.append(self.dump(data))
        game.advance(data, '{"action":"undo"}', BoomRng())
        stages.append(self.dump(data))
        game.advance(data, '{"action":"reset"}', BoomRng())
        stages.append(self.dump(data))
        game.advance(data, '{"action":"level","value":"easy"}', BoomRng())
        stages.append(self.dump(data))
        pairs = optimal_sequence(3)
        for index, pair in enumerate(pairs):
            if index == 3:
                clock.now = 1009.0
            game.advance(data, move_json(*pair), BoomRng())
            stages.append(self.dump(data))
        self.assertTrue(game.public(data)["finished"])
        stages.append(self.dump(data))
        view = game.public(data)
        stages.append(self.dump(view))
        fresh = game.restart({}, BoomRng(), view)
        stages.append(self.dump(fresh))
        game.concede(fresh)
        stages.append(self.dump(fresh))
        stages.append(self.dump(game.public(fresh)))
        for index, stage in enumerate(stages):
            with self.subTest(stage=index):
                text = json.dumps(stage, ensure_ascii=False, allow_nan=False)
                self.assertEqual(json.loads(text), stage)
                if isinstance(stage, dict) and "pegs" in stage:
                    self.assertEqual(len(stage["pegs"]), 3)

    def test_state_json_roundtrip_matches_behaviour(self):
        self.move(0, 2)
        self.move(0, 1)
        self.game.hint(self.data)
        self.clock.now = 1008.0
        original = snapshot(self.data)
        reloaded = self.dump(original)
        self.assertEqual(reloaded, original)
        self.assertEqual(self.view(reloaded), self.view(self.data))
        hint = self.view(self.data)["hint"]
        copy_a = snapshot(original)
        copy_b = self.dump(original)
        first = self.game.advance(copy_a, move_json(hint["from"], hint["to"]), self.rng)
        second = self.game.advance(copy_b, move_json(hint["from"], hint["to"]), self.rng)
        self.assertEqual(first.facts, second.facts)
        self.assertEqual(copy_a, copy_b)
        self.assertEqual(self.view(copy_b)["pegs"], self.view(copy_a)["pegs"])
        self.assertEqual(self.view(copy_b)["last_event"], self.view(copy_a)["last_event"])

    def test_all_public_values_are_plain_json_types(self):
        self.move(0, 2)
        self.game.hint(self.data)
        self.clock.now = 1009.0
        self.move(0, 1)
        data = self.data_for("easy")
        self.win(data, "easy", elapsed=5.0)
        for view in (self.view(), self.game.public(data)):
            def walk(value):
                if value is None or type(value) in (bool, int, float, str):
                    return
                if type(value) is list:
                    for item in value:
                        walk(item)
                    return
                if type(value) is dict:
                    for key, item in value.items():
                        self.assertIs(type(key), str)
                        walk(item)
                    return
                self.fail(f"non-JSON type in public view: {type(value)!r}")
            walk(view)
            compact = json.dumps(view, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            self.assertEqual(json.loads(compact), view)
            self.assertLess(len(compact.encode("utf-8")), 4096)

    def test_event_seq_is_monotonic_and_rejections_do_not_bump_it(self):
        self.assertEqual(self.data["event_seq"], 0)
        self.advance("bad")
        self.assertEqual(self.data["event_seq"], 0)
        self.game.hint(self.data)
        self.assertEqual(self.data["event_seq"], 1)
        self.move(0, 0)
        self.assertEqual(self.data["event_seq"], 1)
        self.move(0, 2)
        self.assertEqual(self.data["event_seq"], 2)
        self.game.hint(self.data)
        self.assertEqual(self.data["event_seq"], 3)
        self.advance('{"action":"undo"}')
        self.assertEqual(self.data["event_seq"], 4)
        self.advance('{"action":"reset"}')
        self.assertEqual(self.data["event_seq"], 5)
        self.advance('{"action":"level","value":"easy"}')
        self.assertEqual(self.data["event_seq"], 6)
        self.game.hint(self.data)
        self.assertEqual(self.data["event_seq"], 7)
        self.move(0, 2)
        self.assertEqual(self.data["event_seq"], 8)
        self.move(0, 2)  # big on small: rejected
        self.assertEqual(self.data["event_seq"], 8)
        self.advance('{"action":"undo"}')
        self.assertEqual(self.data["event_seq"], 9)
        self.advance('{"action":"reset"}')
        self.assertEqual(self.data["event_seq"], 10)
        self.game.concede(self.data)
        self.assertEqual(self.data["event_seq"], 11)
        self.game.concede(self.data)
        self.assertEqual(self.data["event_seq"], 11)
        for payload in ('{"action":"level","value":"classic"}', '{"action":"reset"}',
                        '{"action":"undo"}', move_json(0, 1)):
            self.game.advance(self.data, payload, self.rng)
            self.assertEqual(self.data["event_seq"], 11)
        self.game.hint(self.data)
        self.assertEqual(self.data["event_seq"], 11)
        self.assertEqual(self.data["last_event"]["seq"], 11)
        self.assertEqual(self.data["last_event"]["type"], "stopped")

    def test_no_rng_is_touched_during_a_whole_round(self):
        game = HanoiGame(FakeClock())
        rng = BoomRng()
        data = game.start({}, rng)
        game.hint(data)
        data = game.restart({}, rng, game.public(data))
        for source, target in optimal_sequence(3):
            if data["difficulty"] != "easy":
                game.advance(data, '{"action":"level","value":"easy"}', rng)
            game.advance(data, move_json(source, target), rng)
        game.hint(game.start({}, rng))
        game.concede(data)
        game.hint(data)
        self.assertTrue(game.public(data)["finished"])

    def test_public_contract_can_be_projected_by_scene_details(self):
        # Mirrors how framework.committed_scene feeds a public view into scene_details.
        snapshot = self.view()
        details = self.game.scene_details(snapshot)
        self.assertIsNotNone(details)
        scene = {"game": "汉诺塔", "phase": "playing", "outcome": "", "updated": 1.0,
                 "player_roles": HanoiGame.player_roles, **details,
                 "result": "尚未结束"}
        self.assertEqual(scene["game"], "汉诺塔")
        self.assertEqual(scene["outcome"], "")
        self.assertEqual(scene["result"], "尚未结束")
        self.assertEqual(scene["progress"], "0/4")
        self.assertEqual(scene["last_action"], "尚未开始")
        json.dumps(scene, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
