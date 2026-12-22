"""海战棋 (Battleship): rules, hidden-info projection, hunting AI and best record.

Coverage map
------------
* metadata / alias + icon uniqueness / registration compatibility;
* random fleet placement (5 ships, lengths 4-3-3-2-2, 14 cells, straight,
  in bounds, no overlap), rng determinism, reroll/start timing and idempotence;
* firing: hit keeps the turn, miss hands over to the AI, sinking/revealing,
  win/loss/concede/stop terminals, strict rejection of malformed input with
  zero state changes;
* the public projection: explicit allowlist, deep copies, board codes, fleet
  counts, hidden enemy cells (afloat ships never cross the boundary), viewer
  independence, hostile/damaged structures;
* hunting AI: legal unique shots, follow-up around open hits, sinking the
  chased ship, finishing the last cell, no access to hidden enemy layout or
  rng/model, bounded latency;
* hint: non-mutating, legal, public-information-only;
* best_shots: first win, strict improvement, equal/worse wins, loss/concede
  keep the record, restart restores it, party/pvp are not persisted by
  state.record_bests (using a patched BEST_FIELDS until the registry lands);
* copy helpers (opening/instructions/describe_action/hint/scene_details),
  full-game invariants over several seeds, and party/framework compatibility.
"""

import asyncio
import copy
import json
import random
import re
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together import battleship as bs  # noqa: E402
from astrbot_plugin_play_together import state as state_module  # noqa: E402
from astrbot_plugin_play_together.battleship import (  # noqa: E402
    AI_DELAY,
    AI_DELAY_HIT,
    BATTLESHIP_KEYS,
    BattleshipGame,
    ENEMY_HIT,
    ENEMY_MISS,
    ENEMY_SUNK,
    ENEMY_UNKNOWN,
    EVENT_PUBLIC_KEYS,
    FILES,
    FLEET_LENGTHS,
    FLEET_NAMES,
    FLEET_PUBLIC_KEYS,
    FLEET_SPECS,
    MY_MISS,
    MY_SHIP,
    MY_SHIP_HIT,
    MY_UNKNOWN,
    PUBLIC_KEYS,
    SHOT_PUBLIC_KEYS,
    SHIPS_TOTAL,
    SIZE,
    STAGE_BATTLE,
    STAGE_PLACING,
    STATUS_BOT_WON,
    STATUS_PLAYING,
    STATUS_PLACING,
    STATUS_STOPPED,
    STATUS_USER_WON,
    TERMINAL_STATUSES,
    TOTAL_SHIP_CELLS,
    choose_shot,
    coord_text,
)
from astrbot_plugin_play_together.game_api import CASUAL_GAMES, Game, Turn  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_ALIASES = ("battleship", "海战棋", "海战", "战舰", "舰队", "舰队对决", "沉船")
WATER = [(r, c) for r in range(SIZE) for c in range(SIZE)]
MISS = "miss"
HIT = "hit"


# ------------------------------------------------------------------ helpers
def make_game(seed=7, *, started=False):
    game = BattleshipGame()
    rng = random.Random(seed)
    data = game.start({}, rng)
    if started:
        game.advance(data, {"action": "start"}, rng)
    return game, data, rng


def enemy_cells(data):
    return [(cell[0], cell[1]) for ship in data["enemy_ships"] for cell in ship["cells"]]


def own_cells(data):
    return [(cell[0], cell[1]) for ship in data["my_ships"] for cell in ship["cells"]]


def fire(game, data, rng, row, col):
    return game.advance(data, {"action": "fire", "row": row, "col": col}, rng)


def fire_json(game, data, rng, row, col):
    return game.advance(data, json.dumps({"action": "fire", "row": row, "col": col}), rng)


def ai_play(game, data, rng=None):
    return asyncio.run(game.ai_turn(data, random.Random(0) if rng is None else rng, None))


def water_cells(data, side="enemy"):
    """Unshot cells that hold no ship on *side* (enemy = the player's target)."""
    occupied = set(enemy_cells(data) if side == "enemy" else own_cells(data))
    log = data["player_log"] if side == "enemy" else data["ai_log"]
    shot = {(item["row"], item["col"]) for item in log}
    return [cell for cell in WATER if cell not in occupied and cell not in shot]


def valid_layout(ships):
    """Structural checks for a five-ship fleet; returns the set of cells."""
    if not isinstance(ships, list) or len(ships) != SHIPS_TOTAL:
        return None
    if tuple(ship["length"] for ship in ships) != FLEET_LENGTHS:
        return None
    cells = []
    for index, ship in enumerate(ships):
        if ship["id"] != index or ship["name"] != FLEET_NAMES[index]:
            return None
        coords = [tuple(cell) for cell in ship["cells"]]
        if len(coords) != ship["length"]:
            return None
        if any(not (0 <= r < SIZE and 0 <= c < SIZE) for r, c in coords):
            return None
        rows = {r for r, _ in coords}
        cols = {c for _, c in coords}
        ordered = sorted(coords)
        if len(rows) == 1:
            if [c for _, c in ordered] != list(range(ordered[0][1], ordered[0][1] + ship["length"])):
                return None
        elif len(cols) == 1:
            if [r for r, _ in ordered] != list(range(ordered[0][0], ordered[0][0] + ship["length"])):
                return None
        else:
            return None
        cells.extend(coords)
    if len(set(cells)) != TOTAL_SHIP_CELLS:
        return None
    return set(cells)


def public_choose(view):
    """The human-side hint chooser from nothing but the public projection."""
    tried, unavailable, open_hits = set(), set(), set()
    for row in range(SIZE):
        for col in range(SIZE):
            code = view["enemy_board"][row][col]
            if code == ENEMY_MISS:
                tried.add((row, col))
                unavailable.add((row, col))
            elif code == ENEMY_HIT:
                tried.add((row, col))
                open_hits.add((row, col))
            elif code == ENEMY_SUNK:
                tried.add((row, col))
                unavailable.add((row, col))
    lengths = [ship["length"] for ship in view["enemy_fleet"] if not ship["sunk"]]
    return choose_shot(tried, unavailable, open_hits, lengths)


def collect_pair_coords(node, found, skip_keys=()):
    """Collect coordinate-like pairs from a public structure, skipping *skip_keys*."""
    if isinstance(node, dict):
        row, col = node.get("row"), node.get("col")
        if type(row) is int and type(col) is int:
            found.add((row, col))
        for key, value in node.items():
            if key in skip_keys:
                continue
            collect_pair_coords(value, found, skip_keys)
    elif isinstance(node, list):
        if len(node) == 2 and all(type(value) is int for value in node):
            found.add((node[0], node[1]))
        else:
            for value in node:
                collect_pair_coords(value, found, skip_keys)


def battle_with_misses(seed, misses, *, best_shots=None):
    """A battle state where the player already fired *misses* shots at water.

    The log only contains genuinely empty enemy cells, so the projection is
    fully consistent; it simply lets the best-record tests reach a win after
    an exact number of shots without waiting on AI turns.
    """
    game, data, rng = make_game(seed, started=True)
    if best_shots is not None:
        data["best_shots"] = best_shots
    water = water_cells(data)
    chosen = water[:misses]
    data["player_log"] = [{"row": r, "col": c} for r, c in chosen]
    data["event_seq"] = len(chosen)
    data["next"] = "human"
    if chosen:
        data["last_event"] = {"seq": len(chosen), "type": "fire", "actor": "human",
                              "row": chosen[-1][0], "col": chosen[-1][1],
                              "coord": coord_text(*chosen[-1]), "hit": False, "sunk": False,
                              "ship": None, "ship_id": None}
    return game, data, rng


def win_by_sinking(game, data, rng):
    """Fire at every enemy cell in order; the last shot must end the game."""
    cells = enemy_cells(data)
    turn = None
    for index, (row, col) in enumerate(cells):
        turn = fire(game, data, rng, row, col)
        if index < len(cells) - 1:
            assert not turn.finished, "the game ended before the whole fleet was sunk"
            assert data["next"] == "human", "a hit must keep the turn"
        else:
            assert turn.finished and turn.outcome == STATUS_USER_WON
    return turn


def own_layout_covering(cells_by_ship):
    """Build a valid own fleet from explicit cell lists (id/name/length filled)."""
    ships = []
    for index, cells in enumerate(cells_by_ship):
        spec = FLEET_SPECS[index]
        ships.append({"id": spec["id"], "name": spec["name"], "length": spec["length"],
                      "cells": [[row, col] for row, col in cells]})
    return ships


@contextmanager
def best_fields_include_best_shots():
    """Pretend the lead already added ``best_shots`` to state.BEST_FIELDS."""
    current = tuple(state_module.BEST_FIELDS)
    patched = current if "best_shots" in current else current + ("best_shots",)
    with mock.patch.object(state_module, "BEST_FIELDS", patched):
        yield


# ==========================================================================
# Metadata / registration contract
# ==========================================================================
class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.game = BattleshipGame()

    def test_exported_keys_contract(self):
        self.assertEqual(BATTLESHIP_KEYS, ("battleship",))
        self.assertEqual(bs.GAME_KEY, "battleship")
        self.assertEqual(bs.GAME_NAME, "海战棋")

    def test_is_a_real_game_instance(self):
        self.assertIsInstance(self.game, Game)
        self.assertEqual(type(self.game).__name__, "BattleshipGame")
        self.assertEqual(self.game.name, "海战棋")
        self.assertEqual(self.game.short_name, "海战棋")
        self.assertEqual(self.game.icon, "舰")
        self.assertEqual(self.game.category, CASUAL_GAMES)
        self.assertEqual(self.game.category.key, "casual")
        self.assertEqual(self.game.duration, "5–10 分钟")
        self.assertEqual(self.game.web_script, "games/battleship.js")

    def test_description_is_a_short_card_sentence(self):
        text = self.game.description
        self.assertIsInstance(text, str)
        self.assertTrue(text.strip())
        self.assertLessEqual(len(text), 28, f"卡片短句过长: {len(text)}")
        self.assertGreaterEqual(len(text), 8)
        self.assertNotIn("\n", text)
        for word in ("战舰", "击沉"):
            self.assertIn(word, text)

    def test_required_aliases(self):
        aliases = {alias.casefold() for alias in self.game.aliases}
        for alias in REQUIRED_ALIASES:
            self.assertIn(alias.casefold(), aliases, f"缺少别名 {alias}")
        self.assertIn("battleship", aliases)
        # the canonical key/name are always searchable through game_terms too
        from astrbot_plugin_play_together.games import game_terms
        terms = game_terms("battleship", self.game)
        for alias in REQUIRED_ALIASES:
            self.assertIn(alias.casefold(), terms)
        self.assertEqual(len(aliases), len(self.game.aliases), "别名大小写重复")

    def test_aliases_and_icon_do_not_collide_with_existing_games(self):
        from astrbot_plugin_play_together.games import GAMES, game_terms
        mine = game_terms("battleship", self.game)
        for key, other in GAMES.items():
            if key == "battleship":
                continue
            shared = mine & game_terms(key, other)
            self.assertFalse(shared, f"别名与 {key} 冲突: {shared}")
            self.assertNotEqual(other.icon, self.game.icon, f"icon 与 {key} 冲突")
        icons = [other.icon for key, other in GAMES.items() if key != "battleship"]
        self.assertNotIn("舰", icons)
        self.assertEqual(len(icons), len(set(icons)), "已有游戏的 icon 应保持唯一")

    def test_icon_and_aliases_survive_registration(self):
        from astrbot_plugin_play_together import games as games_module
        added = "battleship" not in games_module.GAMES
        try:
            if added:
                games_module.register_game("battleship", BattleshipGame())
            self.assertIs(games_module.game_key("海战"), "battleship")
            self.assertIs(games_module.game_key("battleship"), "battleship")
            self.assertIs(games_module.game_key("沉船"), "battleship")
            self.assertIs(games_module.game_key("舰队对决"), "battleship")
            icons = [game.icon for game in games_module.GAMES.values()]
            self.assertEqual(len(icons), len(set(icons)))
        finally:
            if added:
                games_module.GAMES.pop("battleship", None)

    def test_controls_and_assets(self):
        controls = self.game.controls({})
        self.assertEqual(controls["type"], "custom")
        self.assertEqual(controls["concede_label"], "认输")
        self.assertEqual(controls["again_label"], "再来一局")
        self.assertIsNot(controls.get("hint"), False)
        self.assertTrue((ROOT / "web" / "games" / "battleship.js").is_file())
        self.assertTrue((ROOT / "web" / "games-battleship.css").is_file())

    def test_no_forced_companion_speech(self):
        self.assertFalse(getattr(self.game, "companion_speech", False))
        self.assertFalse(getattr(BattleshipGame, "companion_speech", False))

    def test_quick_messages_and_roles(self):
        self.assertGreaterEqual(len(self.game.quick_messages), 3)
        for entry in self.game.quick_messages:
            self.assertEqual(len(entry), 2)
            self.assertTrue(all(isinstance(text, str) and text.strip() for text in entry))
        self.assertIn("human", self.game.player_roles)
        self.assertIn("ai", self.game.player_roles)
        self.assertTrue(all(isinstance(text, str) and text.strip() for text in self.game.player_roles.values()))


# ==========================================================================
# Placement / rng
# ==========================================================================
class PlacementTests(unittest.TestCase):
    def test_public_constants(self):
        self.assertEqual(SIZE, 8)
        self.assertEqual(FLEET_LENGTHS, (4, 3, 3, 2, 2))
        self.assertEqual(TOTAL_SHIP_CELLS, 14)
        self.assertEqual(SHIPS_TOTAL, 5)
        self.assertEqual(FILES, "ABCDEFGH")
        self.assertEqual(tuple(spec["length"] for spec in FLEET_SPECS), FLEET_LENGTHS)
        self.assertEqual(len(set(FLEET_NAMES)), 5)
        self.assertEqual(len({FLEET_SPECS[i]["id"] for i in range(5)}), 5)

    def test_start_state(self):
        game, data, _ = make_game(3)
        view = game.public(data)
        self.assertEqual((data["stage"], data["status"], data["next"]), ("placing", "placing", "human"))
        self.assertEqual(data["outcome"], "")
        self.assertEqual(data["event_seq"], 0)
        self.assertEqual((data["player_log"], data["ai_log"]), ([], []))
        self.assertIsNone(data["best_shots"])
        self.assertFalse(data["new_best_shots"])
        self.assertEqual((view["stage"], view["status"], view["next"]), ("placing", "placing", "human"))
        self.assertFalse(view["finished"])
        self.assertEqual((view["shots"], view["hits"], view["ai_shots"], view["ai_hits"]), (0, 0, 0, 0))
        self.assertEqual((view["accuracy"], view["ai_accuracy"], view["streak"]), (0, 0, 0))
        self.assertEqual(view["fleet_cells"], 14)
        self.assertIsNone(view["last_shot"])
        self.assertIsNone(view["last_ai_shot"])
        self.assertEqual(view["last_event"]["type"], "new_game")

    def test_fleets_are_valid_for_many_seeds(self):
        game = BattleshipGame()
        for seed in range(40):
            data = game.start({}, random.Random(seed))
            for field in ("my_ships", "enemy_ships"):
                cells = valid_layout(data[field])
                self.assertIsNotNone(cells, f"seed {seed} 的 {field} 不合法: {data[field]}")
                self.assertEqual(len(cells), 14)
                self.assertEqual(len(data[field]), 5)
                self.assertEqual([ship["length"] for ship in data[field]], [4, 3, 3, 2, 2])

    def test_own_and_enemy_ships_are_independent(self):
        game, data, _ = make_game(11)
        mine = valid_layout(data["my_ships"])
        theirs = valid_layout(data["enemy_ships"])
        self.assertIsNotNone(mine)
        self.assertIsNotNone(theirs)
        # They live on two separate charts; the two layouts should not always match.
        self.assertNotEqual(bs._layout_key(data["my_ships"]), bs._layout_key(data["enemy_ships"]))

    def test_adjacent_ships_are_allowed_but_overlap_is_not(self):
        # Every real deal must be overlap-free; adjacency is fine and common.
        game = BattleshipGame()
        adjacent_seen = False
        for seed in range(30):
            data = game.start({}, random.Random(seed))
            for field in ("my_ships", "enemy_ships"):
                cells = valid_layout(data[field])
                self.assertEqual(len(cells), 14, f"{field} 重叠或越界")
                for row, col in cells:
                    for nr, nc in ((row + 1, col), (row, col + 1)):
                        if (nr, nc) in cells:
                            adjacent_seen = True
        self.assertTrue(adjacent_seen, "随机布阵应偶尔出现相邻舰船（规则允许）")

    def test_same_seed_is_reproducible(self):
        a = BattleshipGame().start({}, random.Random(2026))
        b = BattleshipGame().start({}, random.Random(2026))
        self.assertEqual(a, b)
        self.assertEqual(a["my_ships"], b["my_ships"])
        self.assertEqual(a["enemy_ships"], b["enemy_ships"])

    def test_different_seeds_produce_different_layouts(self):
        game = BattleshipGame()
        keys = set()
        for seed in range(12):
            data = game.start({}, random.Random(seed))
            keys.add(bs._layout_key(data["my_ships"]))
        self.assertGreaterEqual(len(keys), 10, "12 个种子应产生大多数不同的阵型")
        # Different rng instances are honoured, not a hidden global seed.
        one = game.start({}, random.Random(1))
        two = game.start({}, random.Random(2))
        self.assertNotEqual(bs._layout_key(one["my_ships"]), bs._layout_key(two["my_ships"]))

    def test_stub_rng_without_random_methods_still_deals_valid_layout(self):
        class Stub:
            pass

        game = BattleshipGame()
        data = game.start({}, Stub())
        self.assertIsNotNone(valid_layout(data["my_ships"]))
        self.assertIsNotNone(valid_layout(data["enemy_ships"]))
        view = game.public(data)
        self.assertFalse(view["finished"])

    def test_hostile_rng_is_tolerated(self):
        class Boom:
            def randrange(self, *args, **kwargs):
                raise RuntimeError("boom")

            def randint(self, *args, **kwargs):
                raise RuntimeError("boom")

            def choice(self, *args, **kwargs):
                raise RuntimeError("boom")

        data = BattleshipGame().start({}, Boom())
        self.assertIsNotNone(valid_layout(data["my_ships"]))
        self.assertIsNotNone(valid_layout(data["enemy_ships"]))

    def test_rng_choice_only_object_is_accepted(self):
        class Chooser:
            def __init__(self):
                self.calls = 0

            def choice(self, seq):
                self.calls += 1
                return seq[0]

        rng = Chooser()
        data = BattleshipGame().start({}, rng)
        self.assertGreater(rng.calls, 0)
        self.assertIsNotNone(valid_layout(data["my_ships"]))

    def test_start_ignores_unknown_config_keys(self):
        game = BattleshipGame()
        data = game.start({"battleship_difficulty": "hard", "unknown": object()}, random.Random(5))
        self.assertEqual(data["stage"], "placing")
        self.assertIsNotNone(valid_layout(data["my_ships"]))
        self.assertIsNotNone(valid_layout(data["enemy_ships"]))

    def test_layout_avoidance_helper_can_differ_even_with_constant_rng(self):
        class Constant:
            def randrange(self, count):
                return 0

            def choice(self, seq):
                return seq[0]

        game = BattleshipGame()
        rng = Constant()
        data = game.start({}, rng)
        old = bs._layout_key(data["my_ships"])
        turn = game.advance(data, {"action": "reroll"}, rng)
        self.assertFalse(turn.finished)
        self.assertNotEqual(bs._layout_key(data["my_ships"]), old)
        self.assertIsNotNone(valid_layout(data["my_ships"]))

    def test_private_state_is_json_safe(self):
        game, data, _ = make_game(9)
        restored = json.loads(json.dumps(data, ensure_ascii=False))
        self.assertEqual(restored, data)
        self.assertEqual(game.public(restored), game.public(data))


# ==========================================================================
# reroll / start timing + idempotence
# ==========================================================================
class RerollStartTests(unittest.TestCase):
    def test_reroll_changes_only_the_own_fleet_and_keeps_the_record(self):
        game, data, rng = make_game(41)
        data["best_shots"] = 27
        enemy_before = copy.deepcopy(data["enemy_ships"])
        old_key = bs._layout_key(data["my_ships"])
        turn = game.advance(data, {"action": "reroll"}, rng)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts.strip())
        self.assertIn("重新布阵", turn.facts)
        self.assertNotEqual(bs._layout_key(data["my_ships"]), old_key)
        self.assertIsNotNone(valid_layout(data["my_ships"]))
        self.assertEqual(data["enemy_ships"], enemy_before, "重新布阵只换自己的阵型")
        self.assertEqual(data["stage"], "placing")
        self.assertEqual(data["status"], "placing")
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["best_shots"], 27)
        self.assertEqual(data["event_seq"], 1)
        self.assertEqual(data["last_event"]["type"], "reroll")
        self.assertEqual(data["last_event"]["actor"], "human")
        self.assertEqual((data["player_log"], data["ai_log"]), ([], []))
        self.assertFalse(data["new_best_shots"])

    def test_repeated_rerolls_never_repeat_the_previous_layout(self):
        game, data, rng = make_game(52)
        keys = [bs._layout_key(data["my_ships"])]
        for _ in range(12):
            game.advance(data, json.dumps({"action": "reroll"}), rng)
            keys.append(bs._layout_key(data["my_ships"]))
            self.assertIsNotNone(valid_layout(data["my_ships"]))
        for before, after in zip(keys, keys[1:]):
            self.assertNotEqual(before, after, "连续两次重新布阵不应完全相同")
        self.assertEqual(data["event_seq"], 12)
        self.assertEqual(data["stage"], "placing")

    def test_reroll_rejected_after_start_without_any_change(self):
        game, data, rng = make_game(8, started=True)
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "reroll"}, rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("开战", turn.facts)
        self.assertIn("没有变化", turn.facts)

    def test_reroll_rejected_after_terminal_without_any_change(self):
        for make in ("win", "concede", "stop"):
            with self.subTest(make=make):
                if make == "win":
                    game, data, rng = battle_with_misses(4, 0)
                    win_by_sinking(game, data, rng)
                elif make == "concede":
                    game, data, rng = make_game(4, started=True)
                    game.concede(data)
                else:
                    game, data, rng = make_game(4, started=True)
                    game.advance(data, {"action": "stop"}, rng)
                before = copy.deepcopy(data)
                turn = game.advance(data, {"action": "reroll"}, rng)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, data["status"])
                self.assertEqual(data, before)
                self.assertIn("再来一局", turn.facts)

    def test_start_moves_to_battle_when_placing(self):
        game, data, rng = make_game(19)
        enemy_before = copy.deepcopy(data["enemy_ships"])
        mine_before = copy.deepcopy(data["my_ships"])
        turn = game.advance(data, {"action": "start"}, rng)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts.strip())
        self.assertIn("作战开始", turn.facts)
        self.assertEqual((data["stage"], data["status"], data["next"]), ("battle", "playing", "human"))
        self.assertEqual(data["outcome"], "")
        self.assertEqual(data["my_ships"], mine_before)
        self.assertEqual(data["enemy_ships"], enemy_before)
        self.assertEqual(data["event_seq"], 1)
        self.assertEqual(data["last_event"], {"seq": 1, "type": "start", "actor": "human", "stage": "battle"})
        view = game.public(data)
        self.assertEqual((view["stage"], view["status"], view["next"], view["finished"]), ("battle", "playing", "human", False))

    def test_start_is_idempotent_after_it_already_started(self):
        game, data, rng = make_game(19, started=True)
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "start"}, rng)
        self.assertFalse(turn.finished)
        self.assertEqual(turn.outcome, "")
        self.assertEqual(data, before, "重复 start 不得改动任何状态")
        self.assertIn("已经", turn.facts)
        self.assertEqual(data["event_seq"], 1)

    def test_start_rejected_after_concede_while_placing(self):
        game, data, rng = make_game(6)
        concede = game.concede(data)
        self.assertEqual((concede.outcome, concede.finished), ("bot_won", True))
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "start"}, rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data, before)

    def test_start_before_placing_only(self):
        game, data, rng = make_game(6)
        self.assertEqual(data["stage"], "placing")
        self.assertFalse(game.public(data)["finished"])
        # firing is refused before start and changes nothing
        before = copy.deepcopy(data)
        turn = fire(game, data, rng, 0, 0)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("布阵", turn.facts)
        self.assertIn("开始作战", turn.facts)

    def test_reroll_keeps_stats_ready_and_never_shoots(self):
        game, data, rng = make_game(15)
        for _ in range(3):
            game.advance(data, {"action": "reroll"}, rng)
        view = game.public(data)
        self.assertEqual((view["shots"], view["hits"], view["ai_shots"], view["ai_hits"]), (0, 0, 0, 0))
        self.assertEqual(view["stage"], "placing")
        self.assertEqual(view["next"], "human")
        self.assertFalse(view["finished"])

    def test_reroll_with_none_rng_still_works(self):
        game, data, _ = make_game(15)
        old = bs._layout_key(data["my_ships"])
        turn = game.advance(data, {"action": "reroll"}, None)
        self.assertFalse(turn.finished)
        self.assertNotEqual(bs._layout_key(data["my_ships"]), old)
        self.assertIsNotNone(valid_layout(data["my_ships"]))


# ==========================================================================
# Firing rules
# ==========================================================================
class FireTests(unittest.TestCase):
    def test_hit_keeps_the_turn_and_is_reported(self):
        game, data, rng = make_game(21, started=True)
        row, col = enemy_cells(data)[0]
        turn = fire(game, data, rng, row, col)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertTrue(turn.facts.strip())
        self.assertIn("命中", turn.facts)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["status"], "playing")
        self.assertEqual(data["player_log"], [{"row": row, "col": col}])
        self.assertEqual(data["event_seq"], 2)
        view = game.public(data)
        self.assertEqual((view["shots"], view["hits"], view["ai_shots"]), (1, 1, 0))
        self.assertEqual(view["accuracy"], 100)
        self.assertEqual(view["enemy_board"][row][col], ENEMY_HIT)
        self.assertEqual(view["hits"], 1)
        self.assertEqual(view["enemy_remaining_cells"], 13)
        self.assertEqual((view["last_shot"]["row"], view["last_shot"]["col"]), (row, col))
        self.assertTrue(view["last_shot"]["hit"])
        self.assertEqual(view["last_shot"]["coord"], coord_text(row, col))
        self.assertEqual(view["last_event"]["type"], "fire")
        self.assertEqual(view["last_event"]["actor"], "human")
        self.assertTrue(view["last_event"]["hit"])
        self.assertEqual(view["streak"], 1)

    def test_miss_hands_the_turn_to_the_ai(self):
        game, data, rng = make_game(21, started=True)
        row, col = water_cells(data)[0]
        turn = fire(game, data, rng, row, col)
        self.assertFalse(turn.finished)
        self.assertEqual(data["next"], "ai")
        self.assertEqual(data["status"], "playing")
        self.assertIn("落空", turn.facts)
        self.assertIn("伙伴", turn.facts)
        view = game.public(data)
        self.assertEqual((view["shots"], view["hits"], view["accuracy"], view["streak"]), (1, 0, 0, 0))
        self.assertEqual(view["enemy_board"][row][col], ENEMY_MISS)
        self.assertFalse(view["last_shot"]["hit"])
        self.assertEqual(view["next"], "ai")
        self.assertEqual(view["turn"], "ai")
        self.assertFalse(view["finished"])

    def test_fire_while_ai_is_aiming_is_a_noop(self):
        game, data, rng = make_game(21, started=True)
        miss = water_cells(data)[0]
        fire(game, data, rng, *miss)
        self.assertEqual(data["next"], "ai")
        before = copy.deepcopy(data)
        turn = fire(game, data, rng, *enemy_cells(data)[0])
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("伙伴", turn.facts)
        self.assertIn("没有改变战局", turn.facts)

    def test_repeated_cell_is_rejected_without_change(self):
        game, data, rng = make_game(21, started=True)
        cell = enemy_cells(data)[0]
        fire(game, data, rng, *cell)
        before = copy.deepcopy(data)
        turn = fire(game, data, rng, *cell)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("已经打过", turn.facts)
        self.assertIn(coord_text(*cell), turn.facts)
        # a missed cell is also "already tried"
        game, data, rng = make_game(21, started=True)
        miss = water_cells(data)[0]
        fire(game, data, rng, *miss)
        ai_play(game, data, rng)
        before = copy.deepcopy(data)
        if data["next"] == "human":
            turn = fire(game, data, rng, *miss)
            self.assertEqual(data, before)
            self.assertIn("已经打过", turn.facts)

    def test_bool_float_string_and_missing_coordinates_are_rejected(self):
        game, data, rng = make_game(21, started=True)
        before = copy.deepcopy(data)
        bad = [
            {"action": "fire", "row": True, "col": 0},
            {"action": "fire", "row": 0, "col": False},
            {"action": "fire", "row": 1.0, "col": 2},
            {"action": "fire", "row": 1, "col": 2.5},
            {"action": "fire", "row": "1", "col": "2"},
            {"action": "fire", "row": "1", "col": 2},
            {"action": "fire", "row": None, "col": 0},
            {"action": "fire", "row": [1], "col": 2},
            {"action": "fire", "row": 1},
            {"action": "fire", "col": 2},
            {"action": "fire"},
            {"action": "fire", "row": True, "col": True},
        ]
        for payload in bad:
            turn = game.advance(data, payload, rng)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before, f"非法坐标改动了状态: {payload}")
            self.assertIn("坐标格式", turn.facts)
            self.assertIn("没有改变战局", turn.facts)

    def test_out_of_bounds_coordinates_are_rejected(self):
        game, data, rng = make_game(21, started=True)
        before = copy.deepcopy(data)
        for row, col in ((-1, 0), (0, -1), (8, 0), (0, 8), (8, 8), (-8, -8), (100, 3)):
            turn = fire(game, data, rng, row, col)
            self.assertFalse(turn.finished)
            self.assertEqual(data, before)
            self.assertIn("越界", turn.facts)
            self.assertIn("没有改变战局", turn.facts)

    def test_json_string_and_dict_payloads_are_equivalent(self):
        game, data, rng = make_game(21, started=True)
        cell = enemy_cells(data)[0]
        t1 = fire_json(game, data, rng, *cell)
        self.assertFalse(t1.finished)
        self.assertEqual(data["next"], "human")
        self.assertEqual(data["player_log"], [{"row": cell[0], "col": cell[1]}])
        # whitespace / extra keys are fine as long as the action is fire and ints are ints
        game2, data2, rng2 = make_game(21, started=True)
        t2 = game2.advance(data2, '  { "action" : "fire", "row": %d, "col": %d, "note": "x" }  '
                           % (cell[0], cell[1]), rng2)
        self.assertFalse(t2.finished)
        self.assertEqual(data2["player_log"], data["player_log"])

    def test_sinking_a_ship_is_announced_and_revealed(self):
        game, data, rng = make_game(31, started=True)
        ship = data["enemy_ships"][1]  # cruiser, length 3
        cells = [tuple(cell) for cell in ship["cells"]]
        for index, (row, col) in enumerate(cells):
            turn = fire(game, data, rng, row, col)
            view = game.public(data)
            entry = view["enemy_fleet"][1]
            if index < len(cells) - 1:
                self.assertFalse(turn.finished)
                self.assertFalse(entry["sunk"])
                self.assertEqual(entry["hits"], index + 1)
                self.assertNotIn("cells", entry, "未沉敌舰不得公开坐标")
                self.assertFalse(view["last_shot"]["sunk"])
                self.assertEqual(view["enemy_board"][row][col], ENEMY_HIT)
            else:
                self.assertFalse(turn.finished, "还剩四艘，不应终局")
                self.assertIn("击沉", turn.facts)
                self.assertTrue(entry["sunk"])
                self.assertEqual(entry["hits"], 3)
                self.assertEqual(entry["remaining"], 0)
                self.assertEqual(entry["cells"], [list(cell) for cell in sorted(cells)])
                self.assertTrue(view["last_shot"]["sunk"])
                self.assertEqual(view["last_shot"]["ship"], "巡洋舰")
                self.assertEqual(view["last_shot"]["ship_hits"], 3)
                self.assertEqual(view["enemy_remaining_ships"], 4)
                self.assertEqual(view["enemy_remaining_cells"], 11)
                for rr, cc in cells:
                    self.assertEqual(view["enemy_board"][rr][cc], ENEMY_SUNK)
                self.assertTrue(all(ship_entry["sunk"] is False
                                    for i, ship_entry in enumerate(view["enemy_fleet"]) if i != 1))
        self.assertEqual(data["next"], "human")

    def test_full_sink_wins_the_game_with_consistent_stats(self):
        game, data, rng = battle_with_misses(5, 0)
        turn = win_by_sinking(game, data, rng)
        self.assertEqual((turn.outcome, turn.finished), ("user_won", True))
        self.assertTrue(turn.generated)
        self.assertIn("全部击沉", turn.facts)
        self.assertEqual(data["status"], "user_won")
        self.assertEqual(data["outcome"], "user_won")
        self.assertEqual(data["next"], "finished")
        self.assertEqual(data["end_reason"], "fleet_destroyed")
        view = game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual((view["outcome"], view["next"], view["turn"], view["status"]),
                         ("user_won", "finished", "finished", "user_won"))
        self.assertEqual(view["end_reason"], "fleet_destroyed")
        self.assertEqual((view["shots"], view["hits"], view["accuracy"], view["streak"]), (14, 14, 100, 14))
        self.assertEqual((view["enemy_remaining_ships"], view["enemy_remaining_cells"]), (0, 0))
        self.assertEqual((view["my_remaining_ships"], view["my_remaining_cells"]), (5, 14))
        self.assertEqual(view["ai_shots"], 0)
        self.assertEqual(view["best_shots"], 14)
        self.assertTrue(view["new_best_shots"])
        self.assertEqual(view["last_shot"]["ship_id"], 4)
        self.assertTrue(view["last_shot"]["sunk"])
        self.assertEqual(view["last_shot"]["coord"], coord_text(*enemy_cells(data)[-1]))
        self.assertEqual(view["last_event"]["type"], "fire")
        self.assertEqual(view["last_event"]["outcome"], "user_won")
        self.assertEqual(view["last_event"]["seq"], data["event_seq"])
        self.assertEqual(len(view["last_event"]), len(set(view["last_event"])))
        for entry in view["enemy_fleet"]:
            self.assertTrue(entry["sunk"])
            self.assertEqual(entry["hits"], entry["length"])
            self.assertEqual(len(entry["cells"]), entry["length"])
        enemy_set = set(enemy_cells(data))
        for row in range(SIZE):
            for col in range(SIZE):
                if (row, col) in enemy_set:
                    self.assertEqual(view["enemy_board"][row][col], ENEMY_SUNK)
                else:
                    self.assertEqual(view["enemy_board"][row][col], ENEMY_UNKNOWN,
                                     "这场胜利只打过舰体格，其余海面应保持未知")
        for ship in data["enemy_ships"]:
            for rr, cc in ship["cells"]:
                self.assertEqual(view["enemy_board"][rr][cc], ENEMY_SUNK)

    def test_actions_after_the_win_are_noops_with_finished_turns(self):
        game, data, rng = battle_with_misses(5, 0)
        win_by_sinking(game, data, rng)
        before = copy.deepcopy(data)
        attempts = [
            game.advance(data, {"action": "start"}, rng),
            game.advance(data, {"action": "reroll"}, rng),
            game.advance(data, {"action": "fire", "row": 0, "col": 0}, rng),
            game.advance(data, {"action": "fire", "row": 0, "col": 0}, rng),
            game.advance(data, {"action": "fire", "row": 99, "col": "x"}, rng),
            game.concede(data),
            game.advance(data, {"action": "stop"}, rng),
        ]
        self.assertEqual(data, before, "终局之后任何动作都必须零变更")
        for turn in attempts:
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "user_won")
            self.assertTrue(turn.facts.strip())
        # repeated concede keeps the original outcome
        turn = game.advance(data, {"action": "concede"}, rng)
        self.assertEqual(turn.outcome, "user_won")
        self.assertEqual(data, before)
        self.assertIsNone(game.ai_delay(data))
        ai_turn = asyncio.run(game.ai_turn(data, rng, None))
        self.assertTrue(ai_turn.finished)
        self.assertEqual(ai_turn.outcome, "user_won")
        self.assertEqual(data, before)

    def test_fire_on_placing_is_a_noop(self):
        game, data, rng = make_game(13)
        before = copy.deepcopy(data)
        turn = game.advance(data, {"action": "fire", "row": 0, "col": 0}, rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        self.assertIn("布阵", turn.facts)

    def test_invalid_action_payloads_are_noops(self):
        game, data, rng = make_game(21, started=True)
        before = copy.deepcopy(data)
        bad = [
            "not json", "", "[]", "null", "42", '"fire"', "{", "{}",
            '{"action": "fly"}', '{"action": 12}', '{"action": null}', '{"action": ["fire"]}',
            '{"action": "FIRE", "row": 0, "col": 0}', '{"row": 0, "col": 0}',
            None, 12, 3.5, ["fire"], b'{"action":"start"}', {"action": "fire", "row": 0, "col": 0, "extra": 1},
        ]
        for payload in bad[:-1]:
            turn = game.advance(data, payload, rng)
            self.assertIsInstance(turn, Turn)
            self.assertFalse(turn.finished, f"非法输入不应结束对局: {payload!r}")
            self.assertEqual(data, before, f"非法输入改动了状态: {payload!r}")
            self.assertTrue(turn.facts.strip())
        self.assertIn("无法识别", game.advance(data, "not json", rng).facts)
        self.assertIn("没看懂", game.advance(data, {"action": "fly"}, rng).facts)

    def test_advance_never_mutates_a_non_dict_state(self):
        game = BattleshipGame()
        for broken in (None, [], "x", 42, {}, {"stage": "battle"}):
            before = copy.deepcopy(broken)
            turn = game.advance(broken, {"action": "start"}, random.Random(0))
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts.strip())
            self.assertEqual(broken, before)

    def test_event_seq_advances_exactly_once_per_accepted_action(self):
        game, data, rng = make_game(21, started=True)
        self.assertEqual(data["event_seq"], 1)
        cell = enemy_cells(data)[0]
        fire(game, data, rng, *cell)
        self.assertEqual(data["event_seq"], 2)
        # rejected shots do not consume a sequence number
        fire(game, data, rng, *cell)
        fire(game, data, rng, 99, 99)
        fire(game, data, rng, *enemy_cells(data)[1])
        self.assertEqual(data["event_seq"], 3)
        self.assertEqual(data["last_event"]["seq"], 3)
        self.assertEqual(game.public(data)["event_seq"], 3)


# ==========================================================================
# Public projection / hidden information
# ==========================================================================
class ProjectionTests(unittest.TestCase):
    def test_view_keys_are_an_explicit_allowlist(self):
        game, data, rng = make_game(71, started=True)
        if not game.public(data)["finished"]:
            hit = enemy_cells(data)[0]
            fire(game, data, rng, *hit)
        view = game.public(data)
        self.assertEqual(set(view), set(PUBLIC_KEYS), "public 的键必须恰好等于白名单")
        self.assertTrue(set(view) <= PUBLIC_KEYS)
        self.assertEqual(view["game_name"], "海战棋")
        self.assertEqual(view["size"], 8)
        for key in ("my_board", "enemy_board", "my_fleet", "enemy_fleet", "shots", "hits",
                    "accuracy", "ai_shots", "ai_hits", "last_shot", "last_ai_shot",
                    "last_event", "best_shots", "new_best_shots", "stage", "next", "status",
                    "finished", "outcome", "end_reason", "rules", "coordinates"):
            self.assertIn(key, view)
        for private in ("my_ships", "enemy_ships", "player_log", "ai_log", "pvp", "seat_names"):
            self.assertNotIn(private, view)

    def test_nested_entry_keys_are_allowlisted(self):
        game, data, rng = battle_with_misses(7, 0)
        win_by_sinking(game, data, rng)
        view = game.public(data)
        for entry in view["my_fleet"] + view["enemy_fleet"]:
            self.assertTrue(set(entry) <= FLEET_PUBLIC_KEYS, set(entry) - FLEET_PUBLIC_KEYS)
        for shot in (view["last_shot"], view["last_ai_shot"]):
            if shot is not None:
                self.assertTrue(set(shot) <= SHOT_PUBLIC_KEYS, set(shot) - SHOT_PUBLIC_KEYS)
        self.assertTrue(set(view["last_event"]) <= EVENT_PUBLIC_KEYS)
        # Playing-state view: shots/events are allowlisted too.
        game, data, rng = make_game(71, started=True)
        fire(game, data, rng, *enemy_cells(data)[0])
        view = game.public(data)
        self.assertTrue(set(view["last_shot"]) <= SHOT_PUBLIC_KEYS)
        self.assertTrue(set(view["last_event"]) <= EVENT_PUBLIC_KEYS)

    def test_my_board_codes_match_the_documented_encoding(self):
        game, data, rng = make_game(72, started=True)
        mine = set(own_cells(data))
        first = next(iter(sorted(mine)))
        fire_at_own = None
        # Play until the AI hit at least one of our cells and missed at least once.
        for _ in range(60):
            view = game.public(data)
            if view["finished"]:
                break
            if data["next"] == "ai":
                ai_play(game, data, rng)
                continue
            miss = water_cells(data)[0]
            fire(game, data, rng, *miss)
            view = game.public(data)
            if view["ai_hits"] >= 1 and view["ai_shots"] > view["ai_hits"]:
                break
            if view["finished"]:
                break
        view = game.public(data)
        tried = {(item["row"], item["col"]) for item in data["ai_log"]}
        hit = {(item["row"], item["col"]) for item in data["ai_log"]} & mine
        for row in range(SIZE):
            for col in range(SIZE):
                code = view["my_board"][row][col]
                self.assertIn(code, (MY_UNKNOWN, MY_SHIP, MY_SHIP_HIT, MY_MISS))
                if (row, col) in hit:
                    self.assertEqual(code, MY_SHIP_HIT)
                elif (row, col) in tried:
                    self.assertEqual(code, MY_MISS)
                elif (row, col) in mine:
                    self.assertEqual(code, MY_SHIP)
                else:
                    self.assertEqual(code, MY_UNKNOWN)
        self.assertEqual(sum(1 for row in view["my_board"] for code in row if code in (MY_SHIP, MY_SHIP_HIT)), 14)

    def test_enemy_board_codes_match_the_documented_encoding(self):
        game, data, rng = make_game(73, started=True)
        enemy = set(enemy_cells(data))
        ships = data["enemy_ships"]
        # Sink one whole ship, and hit another ship only once.
        for row, col in ships[3]["cells"]:
            fire(game, data, rng, row, col)
        other = next(tuple(c) for c in ships[0]["cells"] if tuple(c) not in set(map(tuple, ships[3]["cells"])))
        fire(game, data, rng, *other)
        miss = water_cells(data)[0]
        # next is still human (all hits so far); fire a miss to get ENEMY_MISS on the board
        fire(game, data, rng, *miss)
        view = game.public(data)
        sunk_cells = {tuple(c) for c in ships[3]["cells"]}
        hit_cells = sunk_cells | {other}
        for row in range(SIZE):
            for col in range(SIZE):
                code = view["enemy_board"][row][col]
                self.assertIn(code, (ENEMY_UNKNOWN, ENEMY_MISS, ENEMY_HIT, ENEMY_SUNK))
                if (row, col) in sunk_cells:
                    self.assertEqual(code, ENEMY_SUNK)
                elif (row, col) == other:
                    self.assertEqual(code, ENEMY_HIT)
                elif (row, col) == miss:
                    self.assertEqual(code, ENEMY_MISS)
                else:
                    self.assertEqual(code, ENEMY_UNKNOWN, f"未知格泄露: {(row, col)} = {code}")
        self.assertTrue(all(code == ENEMY_UNKNOWN for row in view["enemy_board"] for code in row
                            if code not in (ENEMY_MISS, ENEMY_HIT, ENEMY_SUNK)))
        self.assertEqual(sum(1 for row in view["enemy_board"] for code in row if code == ENEMY_UNKNOWN),
                         64 - len(hit_cells) - 1)

    def test_fresh_view_never_exposes_any_enemy_ship_cell(self):
        game, data, _ = make_game(74)
        view = game.public(data)
        self.assertTrue(all(code == ENEMY_UNKNOWN for row in view["enemy_board"] for code in row))
        for entry in view["enemy_fleet"]:
            self.assertNotIn("cells", entry)
            self.assertEqual((entry["hits"], entry["sunk"], entry["remaining"]), (0, False, entry["length"]))
        text = json.dumps(view, ensure_ascii=False)
        for row, col in enemy_cells(data):
            self.assertNotIn(coord_text(row, col), text, f"未公开坐标 {coord_text(row, col)} 泄露到 JSON 文本")
        found = set()
        collect_pair_coords(view, found, skip_keys=("my_fleet", "my_board", "enemy_board"))
        self.assertEqual(found, set(), "开局视图里除了我方舰队不应出现任何坐标对")

    def test_afloat_enemy_cells_are_absent_everywhere_after_hits_and_misses(self):
        game, data, rng = make_game(75, started=True)
        ships = data["enemy_ships"]
        # Hit the flagship once; miss twice (using the AI to hand the turn back).
        fire(game, data, rng, *ships[0]["cells"][0])
        for _ in range(2):
            miss = water_cells(data)[0]
            fire(game, data, rng, *miss)
            ai_play(game, data, rng)
            if data["next"] != "human" or data["status"] in TERMINAL_STATUSES:
                break
        view = game.public(data)
        self.assertFalse(view["finished"])
        hit_set = {(item["row"], item["col"]) for item in data["player_log"]} & set(enemy_cells(data))
        revealed = {tuple(c) for c in ships[0]["cells"] if tuple(c) in hit_set}
        unrevealed = set(enemy_cells(data)) - revealed - hit_set
        self.assertTrue(unrevealed, "测试应至少留下一个未公开的敌舰格")
        for row, col in unrevealed:
            self.assertEqual(view["enemy_board"][row][col], ENEMY_UNKNOWN)
        for entry in view["enemy_fleet"]:
            if not entry["sunk"]:
                self.assertNotIn("cells", entry)
        text = json.dumps(view, ensure_ascii=False)
        for row, col in unrevealed:
            self.assertNotIn(coord_text(row, col), text)
        found = set()
        collect_pair_coords(view, found,
                            skip_keys=("my_fleet", "my_board", "enemy_board", "last_ai_shot"))
        found -= hit_set
        for event_key in ("last_event",):
            # ai_fire coordinates refer to our own chart, not the enemy's
            if view[event_key].get("actor") == "ai":
                found.discard((view[event_key].get("row"), view[event_key].get("col")))
        self.assertEqual(found & unrevealed, set(), "未沉敌舰坐标出现在 public 结构中")

    def test_only_sunk_ship_cells_are_revealed(self):
        game, data, rng = make_game(76, started=True)
        ships = data["enemy_ships"]
        # Sink the two-cell frigate; leave everything else afloat.
        for row, col in ships[3]["cells"]:
            fire(game, data, rng, row, col)
        view = game.public(data)
        sunk = {tuple(c) for c in ships[3]["cells"]}
        self.assertEqual(view["enemy_fleet"][3]["cells"], sorted([list(c) for c in sunk]))
        for index, entry in enumerate(view["enemy_fleet"]):
            if index != 3:
                self.assertNotIn("cells", entry)
        for row in range(SIZE):
            for col in range(SIZE):
                if (row, col) in sunk:
                    self.assertEqual(view["enemy_board"][row][col], ENEMY_SUNK)
                else:
                    self.assertEqual(view["enemy_board"][row][col], ENEMY_UNKNOWN)
        # No fleet entry exposes a coordinate pair outside the sunk ship.
        found = set()
        collect_pair_coords(view["enemy_fleet"], found)
        self.assertEqual(found, sunk)

    def test_two_hidden_fleets_are_indistinguishable_at_start(self):
        game, a, _ = make_game(81, started=True)
        _, b, _ = make_game(82, started=True)
        self.assertNotEqual(bs._layout_key(a["enemy_ships"]), bs._layout_key(b["enemy_ships"]))
        mixed = copy.deepcopy(a)
        mixed["enemy_ships"] = copy.deepcopy(b["enemy_ships"])
        # Same own fleet, same (empty) logs, different hidden enemy layout.
        self.assertEqual(json.dumps(game.public(a), ensure_ascii=False),
                         json.dumps(game.public(mixed), ensure_ascii=False))

    def test_public_returns_a_deep_copy(self):
        game, data, rng = make_game(77, started=True)
        fire(game, data, rng, *enemy_cells(data)[0])
        before = copy.deepcopy(data)
        view = game.public(data)
        snapshot = copy.deepcopy(view)
        view["enemy_board"][0][0] = 99
        view["my_board"][0][0] = 99
        view["enemy_fleet"][0]["sunk"] = True
        view["enemy_fleet"][0]["cells"] = [[7, 7]]
        view["last_event"]["type"] = "hacked"
        view["my_fleet"][0]["cells"][0][0] = 7
        view["rules"] = "hacked"
        view["best_shots"] = 1
        self.assertEqual(data, before, "改动 public 返回值不得影响私有状态")
        again = game.public(data)
        self.assertEqual(again, snapshot, "再次调用 public 应得到未被污染的新副本")
        self.assertEqual(again["rules"], snapshot["rules"])
        self.assertNotIn("cells", again["enemy_fleet"][0])

    def test_public_does_not_mutate_state_and_is_stable(self):
        game, data, rng = make_game(78, started=True)
        fire(game, data, rng, *enemy_cells(data)[0])
        before = copy.deepcopy(data)
        first = game.public(data)
        second = game.public(data)
        self.assertEqual(data, before)
        self.assertEqual(first, second)
        self.assertEqual(json.dumps(first, ensure_ascii=False), json.dumps(second, ensure_ascii=False))

    def test_public_is_independent_of_the_viewer(self):
        game, data, rng = make_game(79, started=True)
        fire(game, data, rng, *enemy_cells(data)[0])
        human = game.public(data, "human")
        self.assertEqual(game.public(data, "ai"), human)
        self.assertEqual(game.public(data, None), human)
        self.assertEqual(game.public(data, "spectator"), human)
        self.assertEqual(game.public(data, 123), human)
        self.assertFalse(human["finished"])
        for entry in human["enemy_fleet"]:
            if not entry["sunk"]:
                self.assertNotIn("cells", entry)

    def test_counts_stay_consistent_with_logs(self):
        game, data, rng = make_game(80, started=True)
        for step in range(36):
            view = game.public(data)
            if view["finished"]:
                break
            if data["next"] == "ai":
                ai_play(game, data, rng)
                continue
            cell = public_choose(view)
            self.assertIsNotNone(cell)
            fire(game, data, rng, *cell)
            view = game.public(data)
            enemy = set(enemy_cells(data))
            mine = set(own_cells(data))
            p_tried = {(i["row"], i["col"]) for i in data["player_log"]}
            a_tried = {(i["row"], i["col"]) for i in data["ai_log"]}
            self.assertEqual(view["shots"], len(p_tried))
            self.assertEqual(view["hits"], len(p_tried & enemy))
            self.assertEqual(view["ai_shots"], len(a_tried))
            self.assertEqual(view["ai_hits"], len(a_tried & mine))
            self.assertEqual(len(p_tried), len(data["player_log"]), "玩家不得重复开炮")
            self.assertEqual(len(a_tried), len(data["ai_log"]), "AI 不得重复开炮")
            that = len(data["ai_log"])
            remaining_cells = sum(1 for ship in data["enemy_ships"]
                                  for r, c in ship["cells"] if (r, c) not in p_tried)
            self.assertEqual(view["enemy_remaining_cells"], remaining_cells)
            self.assertEqual(view["enemy_remaining_ships"],
                             sum(1 for ship in data["enemy_ships"]
                                 if any((r, c) not in p_tried for r, c in ship["cells"])))
            self.assertEqual(view["my_remaining_cells"], 14 - len(a_tried & mine))
            self.assertEqual(view["my_remaining_ships"],
                             sum(1 for ship in data["my_ships"]
                                 if any((r, c) not in a_tried for r, c in ship["cells"])))
            self.assertEqual(view["accuracy"], round(view["hits"] * 100 / view["shots"]) if view["shots"] else 0)
            self.assertEqual(view["ai_shots"], that)
            # boards always flood exactly the tried cells with non-unknown codes
            for r in range(SIZE):
                for c in range(SIZE):
                    self.assertEqual(view["enemy_board"][r][c] == ENEMY_UNKNOWN, (r, c) not in p_tried)
                    self.assertEqual(view["my_board"][r][c] == MY_UNKNOWN,
                                     (r, c) not in a_tried and (r, c) not in mine)

    def test_corrupted_last_event_cannot_smuggle_extra_fields(self):
        game, data, rng = make_game(83, started=True)
        fire(game, data, rng, *enemy_cells(data)[0])
        data["last_event"]["enemy_cells"] = copy.deepcopy(enemy_cells(data))
        data["last_event"]["ship"] = "机密旗舰"
        data["last_event"]["secret"] = "TOP-SECRET"
        view = game.public(data)
        self.assertTrue(set(view["last_event"]) <= EVENT_PUBLIC_KEYS)
        self.assertNotIn("enemy_cells", view["last_event"])
        self.assertNotIn("secret", view["last_event"])
        self.assertNotEqual(view["last_event"].get("ship"), "机密旗舰")
        self.assertNotIn("TOP-SECRET", json.dumps(view, ensure_ascii=False))
        # A bogus ship_id is dropped rather than echoed.
        data["last_event"]["ship_id"] = 999
        view = game.public(data)
        self.assertNotIn("ship_id", view["last_event"])

    def test_rules_and_coordinate_copy_describe_the_protocol(self):
        game, data, _ = make_game(84)
        view = game.public(data)
        rules, coordinates = view["rules"], view["coordinates"]
        for word in ("8×8", "命中", "未中", "5 艘", "14 格", "最少炮击"):
            self.assertIn(word, rules)
        for word in ("A–H", "1–8", "row", "col", "my_board", "enemy_board", "未命中", "已击沉"):
            self.assertIn(word, coordinates)
        self.assertNotIn("enemy_ships", rules + coordinates)

    def test_view_remains_json_serializable(self):
        game, data, rng = make_game(85, started=True)
        for _ in range(10):
            view = game.public(data)
            dumped = json.dumps(view, ensure_ascii=False, allow_nan=False)
            self.assertEqual(json.loads(dumped), view)
            if view["finished"] or data["next"] == "ai":
                if view["finished"]:
                    break
                ai_play(game, data, rng)
            else:
                fire(game, data, rng, *public_choose(view))
            if data["status"] in TERMINAL_STATUSES:
                break


# ==========================================================================
# AI: legal, hunting, non-cheating, fast
# ==========================================================================
class AiTests(unittest.TestCase):
    def test_ai_delay_only_when_aiming_and_in_range(self):
        game, data, rng = make_game(91, started=True)
        self.assertIsNone(game.ai_delay(data))
        self.assertIsNone(game.ai_delay(make_game(91)[1]))
        self.assertIsNone(game.ai_delay(None))
        self.assertIsNone(game.ai_delay({}))
        self.assertIsNone(game.ai_delay([]))
        fire(game, data, rng, *water_cells(data)[0])
        delay = game.ai_delay(data)
        self.assertIsNotNone(delay)
        self.assertGreaterEqual(delay, 0.35)
        self.assertLessEqual(delay, 0.55)
        self.assertEqual(delay, AI_DELAY)
        hit_state = copy.deepcopy(data)
        hit_state["ai_log"] = []
        hit_state["next"] = "ai"
        target = choose_shot(set(), set(), set(), [4, 3, 3, 2, 2])
        hit_state["my_ships"] = own_layout_covering([
            [(target[0], target[1]), (target[0], target[1] + 1), (target[0], target[1] + 2), (target[0], target[1] + 3)],
            [(0, 0), (1, 0), (2, 0)], [(0, 6), (1, 6), (2, 6)], [(6, 0), (7, 0)], [(7, 6), (7, 7)],
        ])
        ai_play(game, hit_state, rng)
        self.assertEqual(hit_state["next"], "ai", "AI 命中后应继续开炮")
        self.assertEqual(game.ai_delay(hit_state), AI_DELAY_HIT)
        self.assertGreaterEqual(game.ai_delay(hit_state), 0.4)
        self.assertLessEqual(game.ai_delay(hit_state), AI_DELAY)
        # a finished / placing state never schedules the AI
        game.concede(data)
        self.assertIsNone(game.ai_delay(data))

    def test_ai_turn_is_harmless_when_not_its_turn(self):
        game, data, rng = make_game(92, started=True)
        before = copy.deepcopy(data)
        turn = ai_play(game, data, rng)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before, "轮到玩家时 AI 不得落子")
        self.assertIn("轮到", turn.facts)
        # placing stage
        game, data, rng = make_game(92)
        before = copy.deepcopy(data)
        turn = ai_play(game, data, rng)
        self.assertFalse(turn.finished)
        self.assertEqual(data, before)
        # non-dict / broken states never raise
        for broken in (None, [], "x", {}, {"stage": "battle", "status": "playing", "next": "ai"}):
            before = copy.deepcopy(broken)
            turn = ai_play(game, broken, rng)
            self.assertIsInstance(turn, Turn)
            self.assertEqual(broken, before)
            self.assertTrue(turn.facts.strip())

    def test_ai_turn_after_terminal_is_a_finished_noop(self):
        game, data, rng = make_game(93, started=True)
        game.concede(data)
        before = copy.deepcopy(data)
        turn = ai_play(game, data, rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual(data, before)

    def test_ai_shot_is_legal_and_unique_then_hands_over_on_miss(self):
        game, data, rng = make_game(94, started=True)
        miss = water_cells(data)[0]
        fire(game, data, rng, *miss)
        self.assertEqual(data["next"], "ai")
        before_tried = {(i["row"], i["col"]) for i in data["ai_log"]}
        turn = ai_play(game, data, rng)
        self.assertIsInstance(turn, Turn)
        self.assertEqual(len(data["ai_log"]), len(before_tried) + 1)
        row, col = data["ai_log"][-1]["row"], data["ai_log"][-1]["col"]
        self.assertTrue(0 <= row < SIZE and 0 <= col < SIZE)
        self.assertNotIn((row, col), before_tried)
        self.assertEqual(len({(i["row"], i["col"]) for i in data["ai_log"]}), len(data["ai_log"]))
        last = game.public(data)["last_ai_shot"]
        self.assertIsNotNone(last)
        self.assertEqual((last["row"], last["col"]), (row, col))
        self.assertEqual(last["coord"], coord_text(row, col))
        if (row, col) in set(own_cells(data)):
            self.assertEqual(data["next"], "ai", "命中后 AI 必须继续开炮")
            self.assertTrue(turn.facts.strip())
        else:
            self.assertEqual(data["next"], "human", "未命中后必须交还玩家")
            self.assertIn("落空", turn.facts)
            self.assertIn("轮到你", turn.facts)
            self.assertIsNone(game.ai_delay(data))

    def test_ai_follows_hits_and_sinks_the_chased_ship(self):
        game, data, rng = make_game(95, started=True)
        flagship = [(3, 3), (3, 4), (3, 5), (3, 6)]
        data["my_ships"] = own_layout_covering([
            flagship,
            [(0, 0), (1, 0), (2, 0)],
            [(0, 5), (1, 5), (2, 5)],
            [(6, 0), (7, 0)],
            [(7, 5), (7, 6)],
        ])
        self.assertIsNotNone(valid_layout(data["my_ships"]))
        data["next"] = "ai"
        first = ai_play(game, data, rng)
        self.assertFalse(first.finished)
        self.assertEqual(data["ai_log"], [{"row": 3, "col": 3}], "首炮应是密度最高的 D4")
        self.assertEqual(data["next"], "ai", "第一炮命中，继续")
        self.assertIn("命中", first.facts)
        steps = 1
        while steps < 30:
            view = game.public(data)
            if view["finished"]:
                break
            if view["my_fleet"][0]["sunk"]:
                break
            if data["next"] == "human":
                # Keep the AI at the guns (simulates it getting the next turn
                # again after a miss) so the pursuit can be observed in isolation.
                data["next"] = "ai"
            before = copy.deepcopy(data)
            ai_play(game, data, rng)
            steps += 1
            self.assertNotEqual(data, before)
            tried = {(i["row"], i["col"]) for i in data["ai_log"]}
            self.assertEqual(len(tried), len(data["ai_log"]), "AI 不得重复开炮")
        view = game.public(data)
        self.assertTrue(view["my_fleet"][0]["sunk"], "AI 应沿着命中点追到并击沉 D4 上的旗舰")
        self.assertEqual(sorted(tuple(c) for c in view["my_fleet"][0]["cells"]), sorted(flagship))
        self.assertTrue(set(flagship) <= {(i["row"], i["col"]) for i in data["ai_log"]})
        hit_cells = {(i["row"], i["col"]) for i in data["ai_log"]} & set(own_cells(data))
        self.assertTrue(set(flagship) <= hit_cells)
        # Target mode should finish the chased ship in few extra shots (no random sweep).
        self.assertLessEqual(len(data["ai_log"]), 24)

    def test_ai_targets_adjacent_to_open_hits_throughout_a_full_game(self):
        game = BattleshipGame()
        checked = 0
        for seed in (0, 2, 3, 7, 11):
            rng = random.Random(4000 + seed)
            data = game.start({}, rng)
            game.advance(data, {"action": "start"}, rng)
            while True:
                view = game.public(data)
                if view["finished"]:
                    break
                if data["next"] == "human":
                    cell = public_choose(view)
                    fire(game, data, rng, *cell)
                    view = game.public(data)
                    if view["finished"]:
                        break
                    if data["next"] != "ai":
                        continue  # a hit: the human keeps firing
                # Open hits are own-board hit cells that do not belong to an
                # already sunk ship (sunk ship cells stay code 2 in my_board).
                sunk_cells = {tuple(cell) for ship in view["my_fleet"] if ship["sunk"]
                              for cell in ship.get("cells", [])}
                open_hits = {(r, c) for r in range(SIZE) for c in range(SIZE)
                             if view["my_board"][r][c] == MY_SHIP_HIT} - sunk_cells
                before = {(i["row"], i["col"]) for i in data["ai_log"]}
                ai_play(game, data, rng)
                after = {(i["row"], i["col"]) for i in data["ai_log"]}
                new = after - before
                self.assertEqual(len(new), 1)
                (row, col), = new
                self.assertNotIn((row, col), before, "AI 重复开炮")
                if open_hits:
                    self.assertTrue(any((row + dr, col + dc) in open_hits
                                        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))),
                                    f"有未解决命中 {open_hits} 时，AI 应优先打相邻格，却打了 {(row, col)}")
                    checked += 1
        self.assertGreater(checked, 20, "应覆盖足够多的猎杀回合")

    def test_ai_finishes_the_last_cell_and_wins(self):
        game, data, rng = make_game(96, started=True)
        own = own_cells(data)
        last = own[-1]
        everything_else = [cell for cell in WATER if cell != last]
        data["ai_log"] = [{"row": r, "col": c} for r, c in everything_else]
        data["next"] = "ai"
        data["event_seq"] = len(data["ai_log"])
        data["last_event"] = {"seq": data["event_seq"], "type": "ai_fire", "actor": "ai",
                              "row": everything_else[-1][0], "col": everything_else[-1][1],
                              "coord": coord_text(*everything_else[-1]), "hit": False, "sunk": False,
                              "ship": None, "ship_id": None}
        self.assertIsNotNone(valid_layout(data["my_ships"]))
        before_best = data["best_shots"]
        turn = ai_play(game, data, rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("伙伴", turn.facts)
        self.assertIn("重新布阵", turn.facts)
        self.assertEqual((data["status"], data["outcome"], data["next"]), ("bot_won", "bot_won", "finished"))
        self.assertEqual(data["end_reason"], "fleet_lost")
        self.assertFalse(data["new_best_shots"])
        self.assertEqual(data["best_shots"], before_best)
        self.assertEqual(data["ai_log"][-1], {"row": last[0], "col": last[1]})
        self.assertEqual(len(data["ai_log"]), 64)
        view = game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual((view["outcome"], view["next"], view["end_reason"]), ("bot_won", "finished", "fleet_lost"))
        self.assertEqual((view["my_remaining_ships"], view["my_remaining_cells"]), (0, 0))
        self.assertTrue(view["last_ai_shot"]["hit"])
        self.assertTrue(view["last_ai_shot"]["sunk"])
        self.assertEqual(view["last_event"]["type"], "ai_fire")
        self.assertEqual(view["last_event"]["actor"], "ai")
        self.assertEqual(view["last_event"]["outcome"], "bot_won")
        self.assertTrue(all(entry["sunk"] for entry in view["my_fleet"]))
        self.assertEqual(sum(1 for row in view["my_board"] for code in row if code in (MY_SHIP, MY_SHIP_HIT)), 14)
        self.assertTrue(all(code in (MY_SHIP_HIT, MY_MISS) for row in view["my_board"] for code in row))
        self.assertIsNone(game.ai_delay(data))

    def test_ai_choice_does_not_depend_on_the_hidden_enemy_fleet(self):
        game, data, rng = make_game(97, started=True)
        own = own_cells(data)
        data["ai_log"] = [{"row": r, "col": c} for r, c in own[:4]]
        data["ai_log"] += [{"row": 7, "col": 7}] if (7, 7) not in set(own) else []
        data["next"] = "ai"
        data["event_seq"] = len(data["ai_log"])
        twin = copy.deepcopy(data)
        other = make_game(999)[1]
        self.assertNotEqual(bs._layout_key(twin["enemy_ships"]), bs._layout_key(other["enemy_ships"]))
        twin["enemy_ships"] = copy.deepcopy(other["enemy_ships"])
        self.assertIsNotNone(valid_layout(twin["enemy_ships"]))
        a = copy.deepcopy(data)
        b = copy.deepcopy(twin)
        ai_play(game, a, rng)
        ai_play(game, b, rng)
        self.assertEqual(a["ai_log"], b["ai_log"], "AI 的选点不得受未公开敌舰位置影响")
        # Even if the hidden fleet is junk, AI still fires from its own public knowledge:
        # (state validation would reject junk, so keep a valid but different fleet above.)
        self.assertEqual(len(a["ai_log"]), len(data["ai_log"]) + 1)

    def test_ai_choice_is_independent_of_rng_and_never_calls_the_model(self):
        game, data, rng = make_game(98, started=True)
        own = own_cells(data)
        data["ai_log"] = [{"row": r, "col": c} for r, c in own[:2]]
        data["next"] = "ai"
        data["event_seq"] = len(data["ai_log"])

        class BoomRng:
            def __getattr__(self, name):
                raise AssertionError(f"ai_turn 不应读取 rng: {name}")

        async def forbidden_speak(*args, **kwargs):
            raise AssertionError("ai_turn 不应调用模型")

        a, b, c = copy.deepcopy(data), copy.deepcopy(data), copy.deepcopy(data)
        asyncio.run(game.ai_turn(a, BoomRng(), forbidden_speak))
        ai_play(game, b, random.Random(1))
        asyncio.run(game.ai_turn(c, None, forbidden_speak))
        self.assertEqual(a["ai_log"], b["ai_log"])
        self.assertEqual(a["ai_log"], c["ai_log"])
        self.assertEqual(a["ai_log"][-1], b["ai_log"][-1])

    def test_ai_never_repeats_and_covers_whole_game_without_error(self):
        game = BattleshipGame()
        for seed in range(6):
            rng = random.Random(7000 + seed)
            data = game.start({}, rng)
            game.advance(data, {"action": "start"}, rng)
            seen_ai = set()
            seen_player = set()
            guard = 0
            while guard < 400:
                guard += 1
                view = game.public(data)
                if view["finished"]:
                    break
                if data["next"] == "human":
                    cell = public_choose(view)
                    self.assertIsNotNone(cell)
                    self.assertNotIn(cell, seen_player)
                    seen_player.add(cell)
                    fire(game, data, rng, *cell)
                else:
                    self.assertIsNotNone(game.ai_delay(data))
                    ai_play(game, data, rng)
                    cell = (data["ai_log"][-1]["row"], data["ai_log"][-1]["col"])
                    self.assertNotIn(cell, seen_ai)
                    seen_ai.add(cell)
            view = game.public(data)
            self.assertTrue(view["finished"], f"seed {seed} 未在 400 步内结束")
            self.assertIn(view["outcome"], (STATUS_USER_WON, STATUS_BOT_WON))
            self.assertEqual(len(seen_ai), len(data["ai_log"]))
            self.assertEqual(len(seen_player), len(data["player_log"]))
            self.assertTrue(all(0 <= r < SIZE and 0 <= c < SIZE for r, c in seen_ai))
            # the two shot logs live on different boards and may share coordinates
            self.assertTrue(seen_ai and seen_player)

    def test_ai_decision_latency_is_fast(self):
        game, data, rng = make_game(99, started=True)
        own = own_cells(data)
        data["ai_log"] = [{"row": r, "col": c} for r, c in own[:3]]
        data["next"] = "ai"
        data["event_seq"] = len(data["ai_log"])
        samples = []
        for _ in range(20):
            clone = copy.deepcopy(data)
            start = time.perf_counter()
            ai_play(game, clone, random.Random(0))
            samples.append(time.perf_counter() - start)
        self.assertLess(max(samples), 0.1, f"单步 AI 超过 100ms: {max(samples):.4f}s")
        self.assertLess(sum(samples) / len(samples), 0.02)
        # choose_shot itself is also sub-100ms from a mid-game knowledge set.
        t0 = time.perf_counter()
        for _ in range(20):
            choose_shot({(0, 0), (1, 1), (2, 3)}, {(0, 1), (0, 0), (1, 0)}, {(2, 3)}, [4, 3, 3, 2, 2])
        self.assertLess((time.perf_counter() - t0) / 20, 0.01)

    def test_choose_shot_pure_contract(self):
        self.assertEqual(bs._validated_cells([(1, 2), (1, 2), (9, 9), "x", (0,)]), {(1, 2)})
        # empty board: even parity, in bounds
        first = choose_shot(set(), set(), set(), [4, 3, 3, 2, 2])
        self.assertIsNotNone(first)
        self.assertEqual(first, (3, 3))
        self.assertEqual((first[0] + first[1]) % 2, 0)
        # an open hit pulls the next shot next to it
        follow = choose_shot({(3, 3)}, set(), {(3, 3)}, [4, 3, 3, 2, 2])
        self.assertIn(follow, ((2, 3), (4, 3), (3, 2), (3, 4)))
        # ... but never onto a known miss
        unavailable = {(2, 3), (3, 2), (3, 4)}
        follow = choose_shot({(3, 3)}, unavailable, {(3, 3)}, [4, 3, 3, 2, 2])
        self.assertEqual(follow, (4, 3))
        # full board → None
        everything = set(WATER)
        self.assertIsNone(choose_shot(everything, everything, set(), []))
        # with no ship lengths left (inconsistent knowledge) it still fires legally
        self.assertIn(choose_shot(set(), set(), set(), []), WATER)

    def test_choose_shot_handles_multiple_hits_and_length_constraints(self):
        # Two adjacent hits: only cells extending the run are consistent for a 4 or 3 ship.
        open_hits = {(2, 2), (2, 3)}
        tried = set(open_hits)
        pick = choose_shot(tried, set(), open_hits, [4, 3, 3, 2, 2])
        self.assertIn(pick, {(2, 1), (2, 4)})
        # A hit on the board edge has fewer legal continuations; it must still pick a valid neighbour.
        pick = choose_shot({(0, 0)}, set(), {(0, 0)}, [4, 3, 3, 2, 2])
        self.assertIn(pick, {(0, 1), (1, 0)})
        # Sunk ships' cells in `unavailable` are never chosen and never covered by a new placement.
        tried = {(0, 0), (0, 1), (2, 2), (2, 3), (2, 4)}
        unavailable = {(0, 0), (0, 1)}
        pick = choose_shot(tried, unavailable, {(2, 2), (2, 3), (2, 4)}, [4, 3, 3, 2, 2])
        self.assertIn(pick, {(1, 2), (2, 1), (2, 5), (3, 2), (3, 3), (3, 4)})
        self.assertNotIn(pick, tried | unavailable)

    def test_choose_shot_never_leaves_the_board_or_repeats(self):
        rng = random.Random(4321)
        for _ in range(150):
            tried = set(rng.sample(WATER, rng.randint(0, 45)))
            misses = set(rng.sample(sorted(tried), rng.randint(0, min(12, len(tried))))) if tried else set()
            hits = tried - misses
            lengths = rng.choice(([4, 3, 3, 2, 2], [3, 2, 2], [4, 2], [2], [4, 3, 3]))
            pick = choose_shot(tried, misses, hits, lengths)
            self.assertIsNotNone(pick, (tried, misses, hits, lengths))
            self.assertTrue(0 <= pick[0] < SIZE and 0 <= pick[1] < SIZE)
            self.assertNotIn(pick, tried)


# ==========================================================================
# Hint
# ==========================================================================
class HintTests(unittest.TestCase):
    def test_hint_in_placing_and_terminal(self):
        game, data, rng = make_game(101)
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertIsInstance(turn, Turn)
        self.assertFalse(turn.finished)
        self.assertTrue(turn.generated)
        self.assertIn("布阵", turn.facts)
        self.assertIn("开始作战", turn.facts)
        self.assertEqual(data, before)
        game.advance(data, {"action": "start"}, rng)
        game.advance(data, {"action": "concede"}, rng)
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("再来一局", turn.facts)
        self.assertEqual(data, before)

    def test_hint_waits_while_the_ai_is_aiming(self):
        game, data, rng = make_game(102, started=True)
        fire(game, data, rng, *water_cells(data)[0])
        self.assertEqual(data["next"], "ai")
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertEqual(data, before)
        self.assertFalse(turn.finished)
        self.assertIn("伙伴", turn.facts)

    def test_hint_never_mutates_and_repeats_identically(self):
        game, data, rng = make_game(103, started=True)
        hit = enemy_cells(data)[0]
        fire(game, data, rng, *hit)
        before = copy.deepcopy(data)
        one = game.hint(data)
        two = game.hint(data)
        self.assertEqual(data, before, "hint 不得修改任何状态")
        self.assertEqual(one.facts, two.facts)
        self.assertFalse(one.finished)

    def test_hint_suggests_a_legal_unseen_cell(self):
        game, data, rng = make_game(104, started=True)
        for _ in range(5):
            view = game.public(data)
            if view["finished"] or data["next"] != "human":
                break
            before = copy.deepcopy(data)
            turn = game.hint(data)
            self.assertEqual(data, before)
            text = turn.facts
            match = re.search(r"往 ([A-H][1-8]) 开炮", text)
            self.assertIsNotNone(match, text)
            coord = match.group(1)
            row, col = int(coord[1]) - 1, FILES.index(coord[0])
            self.assertNotEqual(view["enemy_board"][row][col], ENEMY_MISS)
            self.assertNotEqual(view["enemy_board"][row][col], ENEMY_HIT)
            self.assertNotEqual(view["enemy_board"][row][col], ENEMY_SUNK)
            fire(game, data, rng, *public_choose(view))
            if data["next"] == "ai":
                ai_play(game, data, rng)

    def test_hint_prefers_a_neighbour_of_an_open_hit(self):
        game, data, rng = make_game(105, started=True)
        ship = data["enemy_ships"][0]
        cells = [tuple(c) for c in ship["cells"]]
        fire(game, data, rng, *cells[0])  # one hit, ship still afloat
        before = copy.deepcopy(data)
        turn = game.hint(data)
        self.assertEqual(data, before)
        match = re.search(r"往 ([A-H][1-8]) 开炮", turn.facts)
        self.assertIsNotNone(match, turn.facts)
        row, col = int(match.group(1)[1]) - 1, FILES.index(match.group(1)[0])
        r0, c0 = cells[0]
        neighbours = {(r0 - 1, c0), (r0 + 1, c0), (r0, c0 - 1), (r0, c0 + 1)}
        self.assertIn((row, col), neighbours, "单艘船命中后提示应指向命中点相邻的未测格")
        self.assertNotIn((row, col), {(i["row"], i["col"]) for i in data["player_log"]})
        self.assertIn("命中", turn.facts)

    def test_hint_is_derived_only_from_public_knowledge(self):
        game, a, _ = make_game(106, started=True)
        _, b, _ = make_game(107, started=True)
        a = copy.deepcopy(a)
        b = copy.deepcopy(b)
        b["my_ships"] = copy.deepcopy(a["my_ships"])
        a["player_log"] = b["player_log"] = []
        a["ai_log"] = b["ai_log"] = []
        a["next"] = b["next"] = "human"
        a["event_seq"] = b["event_seq"] = 1
        self.assertNotEqual(bs._layout_key(a["enemy_ships"]), bs._layout_key(b["enemy_ships"]))
        hint_a = game.hint(a)
        hint_b = game.hint(b)
        self.assertEqual(hint_a.facts, hint_b.facts, "提示不应随未公开敌舰布局变化")
        # A miss layout that is identical in the public projection gives the same hint too.
        common_water = [cell for cell in WATER
                        if cell not in set(enemy_cells(a)) and cell not in set(enemy_cells(b))]
        for c in copy.deepcopy(a), copy.deepcopy(b):
            c["player_log"] = [{"row": r, "col": col} for r, col in common_water[:3]]
            c["event_seq"] = 4
            c["next"] = "human"
        self.assertEqual(game.public(a)["enemy_board"], game.public(b)["enemy_board"])
        self.assertEqual(game.hint(a).facts, game.hint(b).facts)

    def test_hint_on_broken_state_is_safe(self):
        game = BattleshipGame()
        for broken in (None, [], {}, 42, "oops", {"my_ships": "x"}):
            turn = game.hint(broken)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts.strip())


# ==========================================================================
# Best record + restart
# ==========================================================================
class BestRecordTests(unittest.TestCase):
    def test_first_win_sets_the_record(self):
        game, data, rng = battle_with_misses(201, 3)
        self.assertIsNone(game.public(data)["best_shots"])
        self.assertFalse(game.public(data)["new_best_shots"])
        win_by_sinking(game, data, rng)
        view = game.public(data)
        self.assertEqual(view["shots"], 17)
        self.assertEqual(view["best_shots"], 17)
        self.assertTrue(view["new_best_shots"])
        self.assertEqual(data["best_shots"], 17)

    def test_worse_or_equal_win_keeps_the_record_and_is_not_new_best(self):
        game, data, rng = battle_with_misses(202, 2, best_shots=17)
        win_by_sinking(game, data, rng)
        view = game.public(data)
        self.assertEqual(view["shots"], 16)
        self.assertEqual(view["best_shots"], 16, "严格更少必须刷新")
        self.assertTrue(view["new_best_shots"])
        # Now win again with 17 missing shots: worse than 16 → not a new best.
        game2, data2, rng2 = battle_with_misses(202, 3, best_shots=16)
        turn2 = win_by_sinking(game2, data2, rng2)
        view2 = game2.public(data2)
        self.assertEqual(view2["shots"], 17)
        self.assertEqual(view2["best_shots"], 16)
        self.assertFalse(view2["new_best_shots"])
        self.assertEqual(data2["best_shots"], 16)
        self.assertIn("没有刷新", turn2.facts)
        # Equal to the record → not a new best.
        game3, data3, rng3 = battle_with_misses(202, 2, best_shots=16)
        win_by_sinking(game3, data3, rng3)
        view3 = game3.public(data3)
        self.assertEqual(view3["shots"], 16)
        self.assertEqual(view3["best_shots"], 16)
        self.assertFalse(view3["new_best_shots"], "追平纪录不算刷新")

    def test_best_is_strictly_improved_only(self):
        game, data, rng = battle_with_misses(203, 4)
        win_by_sinking(game, data, rng)
        self.assertEqual((data["best_shots"], data["new_best_shots"]), (18, True))
        # a later win with 14 shots strictly beats 18
        game2, data2, rng2 = make_game(203, started=True)
        data2["best_shots"] = 18
        turn2 = win_by_sinking(game2, data2, rng2)
        view2 = game2.public(data2)
        self.assertEqual(view2["shots"], 14)
        self.assertEqual(view2["best_shots"], 14)
        self.assertTrue(view2["new_best_shots"])
        self.assertIn("刷新", turn2.facts)
        self.assertIn("14", turn2.facts)

    def test_loss_concede_and_stop_never_write_or_clear_the_record(self):
        # simulate a bot win on a state carrying a best record
        game, data, rng = make_game(204, started=True)
        data["best_shots"] = 21
        own = own_cells(data)
        last = own[-1]
        data["ai_log"] = [{"row": r, "col": c} for r, c in WATER if (r, c) != last]
        data["next"] = "ai"
        data["event_seq"] = len(data["ai_log"])
        data["last_event"] = {"seq": data["event_seq"], "type": "ai_fire", "actor": "ai",
                              "row": 0, "col": 0, "coord": "A1", "hit": True, "sunk": False,
                              "ship": "旗舰", "ship_id": 0}
        ai_play(game, data, rng)
        view = game.public(data)
        self.assertEqual(view["outcome"], "bot_won")
        self.assertEqual(view["best_shots"], 21)
        self.assertFalse(view["new_best_shots"])
        self.assertEqual(data["best_shots"], 21)

        for action in ("concede", "stop"):
            with self.subTest(action=action):
                game, data, rng = make_game(205, started=True)
                data["best_shots"] = 21
                data["new_best_shots"] = False
                turn = game.advance(data, {"action": action}, rng)
                self.assertTrue(turn.finished)
                self.assertEqual(turn.outcome, "bot_won" if action == "concede" else "stopped")
                view = game.public(data)
                self.assertEqual(view["best_shots"], 21)
                self.assertFalse(view["new_best_shots"])
                self.assertEqual(data["best_shots"], 21)

    def test_concede_is_a_loss_and_stop_is_not(self):
        game, data, rng = make_game(206, started=True)
        hit = enemy_cells(data)[0]
        fire(game, data, rng, *hit)
        before = game.public(data)
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertIn("认输", turn.facts)
        self.assertIn("负场", turn.facts)
        view = game.public(data)
        self.assertEqual((view["status"], view["outcome"], view["next"], view["finished"]),
                         ("bot_won", "bot_won", "finished", True))
        self.assertEqual(view["end_reason"], "conceded")
        self.assertEqual((view["shots"], view["hits"]), (before["shots"], before["hits"]))
        self.assertEqual(view["best_shots"], before["best_shots"])
        self.assertFalse(view["new_best_shots"])
        self.assertEqual(view["my_remaining_ships"], before["my_remaining_ships"])
        # repeat concede is a no-op keeping the result
        frozen = copy.deepcopy(data)
        late = game.concede(data)
        self.assertTrue(late.finished)
        self.assertEqual(late.outcome, "bot_won")
        self.assertEqual(data, frozen)
        # stop before any shot → stopped, not a loss
        game2, data2, rng2 = make_game(207, started=True)
        turn2 = game2.advance(data2, {"action": "stop"}, rng2)
        self.assertTrue(turn2.finished)
        self.assertEqual(turn2.outcome, "stopped")
        view2 = game2.public(data2)
        self.assertEqual((view2["status"], view2["outcome"], view2["next"]), ("stopped", "stopped", "finished"))
        self.assertEqual(view2["end_reason"], "abandoned")
        self.assertFalse(view2["new_best_shots"])
        self.assertIn("不算胜负", turn2.facts)
        self.assertIsNone(view2["last_shot"])
        self.assertIsNone(view2["last_ai_shot"])
        self.assertEqual((view2["streak"], view2["ai_streak"]), (0, 0))
        self.assertEqual(view2["last_event"]["type"], "abandon")
        self.assertNotIn("row", view2["last_event"])
        frozen = copy.deepcopy(data2)
        self.assertEqual(game2.concede(data2).outcome, "stopped")
        self.assertEqual(data2, frozen)

    def test_concede_during_placing_is_bot_won_and_finished(self):
        game, data, rng = make_game(208)
        turn = game.concede(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "bot_won")
        self.assertEqual((data["status"], data["next"], data["end_reason"]), ("bot_won", "finished", "conceded"))
        self.assertEqual(data["stage"], "placing")
        self.assertTrue(game.public(data)["finished"])
        self.assertFalse(game.public(data)["new_best_shots"])
        self.assertEqual(game.ai_delay(data), None)

    def test_restart_keeps_only_a_valid_best_and_redeals_everything(self):
        game, data, rng = make_game(209, started=True)
        data["best_shots"] = 23
        before_key = bs._layout_key(data["my_ships"])
        enemy_key = bs._layout_key(data["enemy_ships"])
        view = game.public(data)
        fresh = game.restart({}, random.Random(1), view)
        self.assertEqual(fresh["best_shots"], 23)
        self.assertEqual((fresh["stage"], fresh["status"], fresh["next"]), ("placing", "placing", "human"))
        self.assertEqual((fresh["player_log"], fresh["ai_log"]), ([], []))
        self.assertEqual((fresh["outcome"], fresh["event_seq"], fresh["new_best_shots"]), ("", 0, False))
        self.assertIsNotNone(valid_layout(fresh["my_ships"]))
        self.assertIsNotNone(valid_layout(fresh["enemy_ships"]))
        self.assertNotEqual(bs._layout_key(fresh["my_ships"]), before_key, "restart 应尽量避开上一布局")
        self.assertNotEqual(bs._layout_key(fresh["enemy_ships"]), enemy_key)
        view2 = game.public(fresh)
        self.assertEqual((view2["shots"], view2["hits"], view2["best_shots"], view2["finished"]),
                         (0, 0, 23, False))
        self.assertFalse(view2["new_best_shots"])

    def test_restart_accepts_only_real_ints_in_range(self):
        game = BattleshipGame()
        for value in (14, 20, 64):
            fresh = game.restart({}, random.Random(3), {"best_shots": value})
            self.assertEqual(fresh["best_shots"], value)
            self.assertEqual(game.public(fresh)["best_shots"], value)
        for value in (None, 13, 65, 0, -5, "24", 24.0, True, False, [24], {"n": 24}):
            fresh = game.restart({}, random.Random(3), {"best_shots": value})
            self.assertIsNone(fresh["best_shots"], f"非法 best_shots 应被忽略: {value!r}")
            self.assertIsNone(game.public(fresh)["best_shots"])
            self.assertFalse(fresh["new_best_shots"])

    def test_restart_tolerates_hostile_previous_views(self):
        game = BattleshipGame()
        for previous in (None, [], "x", 42, {}, {"best_shots": 20, "my_fleet": "junk"},
                         {"best_shots": 20, "my_fleet": [{"cells": [[0, 0]]}]},
                         {"best_shots": 20, "my_fleet": [{"length": 4, "cells": [[0, 0], [0, 1], [0, 2], [0, 3]]}] * 5}):
            fresh = game.restart({}, random.Random(11), previous)
            self.assertIsNotNone(valid_layout(fresh["my_ships"]))
            self.assertIsNotNone(valid_layout(fresh["enemy_ships"]))
            self.assertEqual(fresh["stage"], "placing")
            self.assertFalse(fresh["new_best_shots"])

    def test_restart_without_previous_view_starts_clean(self):
        game = BattleshipGame()
        fresh = game.restart({}, random.Random(3), {})
        self.assertIsNone(fresh["best_shots"])
        self.assertEqual(game.public(fresh)["best_shots"], None)

    def test_best_record_round_trip_through_public_view(self):
        game, data, rng = battle_with_misses(210, 1)
        win_by_sinking(game, data, rng)
        first = game.public(data)
        self.assertEqual(first["best_shots"], 15)
        # mimic main.py: previous_view = last saved public view
        fresh = game.restart({}, random.Random(4), copy.deepcopy(first))
        self.assertEqual(fresh["best_shots"], 15)
        game.advance(fresh, {"action": "start"}, rng)
        win_by_sinking(game, fresh, rng)
        second = game.public(fresh)
        self.assertEqual(second["shots"], 14)
        self.assertEqual(second["best_shots"], 14)
        self.assertTrue(second["new_best_shots"])
        fresh2 = game.restart({}, random.Random(5), second)
        self.assertEqual(fresh2["best_shots"], 14)
        self.assertFalse(fresh2["new_best_shots"])


# ==========================================================================
# Persistence via state.record_bests + setup requirements
# ==========================================================================
class PersistenceTests(unittest.TestCase):
    def _finished_view(self, best=18):
        game, data, rng = battle_with_misses(301, best - 14)
        win_by_sinking(game, data, rng)
        view = game.public(data)
        self.assertEqual(view["best_shots"], best)
        return game, view

    def test_solo_finished_view_is_recorded_when_best_shots_is_a_best_field(self):
        game, view = self._finished_view(18)
        target = SimpleNamespace(game_bests={})
        room = SimpleNamespace(mode="solo", player_id="web:u-1", game="battleship")
        with best_fields_include_best_shots():
            saved = state_module.PlayState().record_bests(target, room, view)
        self.assertTrue(saved)
        self.assertEqual(target.game_bests["web:u-1"]["battleship"]["best_shots"], 18)
        # A later restart can consume exactly that stored field.
        fresh = game.restart({}, random.Random(9), target.game_bests["web:u-1"]["battleship"])
        self.assertEqual(fresh["best_shots"], 18)

    def test_party_and_pvp_views_are_never_persisted(self):
        game, view = self._finished_view(19)
        for mode in ("party", "pvp"):
            with self.subTest(mode=mode):
                target = SimpleNamespace(game_bests={})
                room = SimpleNamespace(mode=mode, player_id="web:u-2", game="battleship")
                with best_fields_include_best_shots():
                    saved = state_module.PlayState().record_bests(target, room, view)
                self.assertFalse(saved)
                self.assertEqual(target.game_bests, {})

    def test_record_bests_ignores_non_dict_view_and_missing_player(self):
        target = SimpleNamespace(game_bests={})
        room = SimpleNamespace(mode="solo", player_id="web:u-3", game="battleship")
        with best_fields_include_best_shots():
            state = state_module.PlayState()
            self.assertFalse(state.record_bests(target, room, None))
            self.assertFalse(state.record_bests(target, room, []))
            self.assertFalse(state.record_bests(target, SimpleNamespace(mode="solo", player_id="", game="battleship"),
                                                {"best_shots": 18}))
        self.assertEqual(target.game_bests, {})

    def test_view_exposes_only_public_best_fields_restart_needs(self):
        game, view = self._finished_view(20)
        self.assertIn("best_shots", view)
        self.assertIn("new_best_shots", view)
        self.assertTrue(view["new_best_shots"])
        # no private rule data under those keys
        self.assertIsInstance(view["best_shots"], int)
        self.assertIsInstance(view["new_best_shots"], bool)
        restarted = game.restart({}, random.Random(1), {"best_shots": view["best_shots"]})
        self.assertEqual(restarted["best_shots"], view["best_shots"])

    def test_setup_requirement_is_documented_for_the_registry(self):
        # This is an integration reminder rather than a hard dependency: the test
        # above patches BEST_FIELDS so the suite is green before the lead's
        # one-line state.py change lands.  Once it lands, the direct call works.
        source = (ROOT / "battleship.py").read_text(encoding="utf-8")
        self.assertIn("best_shots", source)
        if "best_shots" in state_module.BEST_FIELDS:
            target = SimpleNamespace(game_bests={})
            room = SimpleNamespace(mode="solo", player_id="web:u-4", game="battleship")
            game, view = self._finished_view(21)
            saved = state_module.PlayState().record_bests(target, room, view)
            self.assertTrue(saved)
            self.assertEqual(target.game_bests["web:u-4"]["battleship"]["best_shots"], 21)


# ==========================================================================
# Copy helpers, scene bridge and harmless damaged inputs
# ==========================================================================
class CopyAndSceneTests(unittest.TestCase):
    def test_opening_mentions_rules_and_phase(self):
        game, data, rng = make_game(401)
        turn = game.opening(data)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.generated)
        self.assertFalse(turn.finished)
        for word in ("海战棋", "8×8", "旗舰", "14 格", "重新布阵", "开始作战", "命中", "A–H", "C4"):
            self.assertIn(word, turn.facts)
        game.advance(data, {"action": "start"}, rng)
        turn = game.opening(data)
        self.assertIn("作战", turn.facts)
        self.assertIn("提示", turn.facts)
        game.concede(data)
        turn = game.opening(data)
        self.assertTrue(turn.finished)
        self.assertIn("再来一局", turn.facts)
        # damaged data never crashes opening
        for broken in (None, {}, {"stage": "placing"}, []):
            opened = game.opening(broken)
            self.assertIsInstance(opened, Turn)
            self.assertTrue(opened.facts.strip())

    def test_instructions_state_coordinates_and_protocol(self):
        game, data, rng = make_game(402, started=True)
        fire(game, data, rng, *enemy_cells(data)[0])
        text = game.instructions(data)
        for word in ("8×8", "旗舰", "enemy_board", "my_board", "A–H", "row", "col", "fire",
                     "reroll", "start", "concede", "stop", "当前阶段：battle", "你已开炮 1 次",
                     "命中 1 次", "最少炮击"):
            self.assertIn(word, text, f"instructions 缺少 {word}")
        # own fleet coordinates are listed (public to the player) but hidden enemy cells are not
        own_coords = {coord_text(r, c) for r, c in own_cells(data)}
        self.assertTrue(any(coord in text for coord in own_coords))
        hidden = [cell for cell in enemy_cells(data) if cell not in set(own_cells(data))]
        for r, c in hidden[:4]:
            coord = coord_text(r, c)
            if coord not in own_coords:
                self.assertNotIn(coord, text, f"instructions 泄露未公开敌舰格 {coord}")
        self.assertNotIn("enemy_ships", text)
        # placing and damaged data
        game, data, _ = make_game(403)
        placing_text = game.instructions(data)
        self.assertIn("当前阶段：placing", placing_text)
        self.assertIn("重新布阵", placing_text)
        broken = game.instructions(None)
        self.assertIn("8×8", broken)
        self.assertIn("损坏", broken)

    def test_describe_action_covers_every_action(self):
        game = BattleshipGame()
        cases = [
            ({"action": "reroll"}, "重新布置"),
            ('{"action": "reroll"}', "重新布置"),
            ({"action": "start"}, "开始作战"),
            ("{\"action\": \"start\"}", "开始作战"),
            ({"action": "fire", "row": 2, "col": 3}, "D3"),
            ('{"action":"fire","row":0,"col":7}', "H1"),
            ({"action": "fire", "row": 2, "col": 3}, "开炮"),
            ({"action": "concede"}, "认输"),
            ({"action": "stop"}, "放弃"),
            ({"action": "fire", "row": 99, "col": 0}, "坐标无效"),
            ({"action": "fire", "row": "2", "col": 3}, "坐标无效"),
            ({"action": "dance"}, "无法识别"),
            ("not json", "无法识别"),
            (None, "无法识别"),
        ]
        for payload, expected in cases:
            text = game.describe_action({}, payload)
            self.assertIsInstance(text, str)
            self.assertIn(expected, text, f"{payload!r} → {text!r}")

    def test_scene_details_are_public_and_describe_each_phase(self):
        game, data, rng = make_game(404)
        placing = game.scene_details(game.public(data))
        self.assertIsNotNone(placing)
        self.assertEqual(placing["stage"], "placing")
        self.assertTrue(placing["finished"] is False)
        self.assertIn("布阵", placing["summary"])
        self.assertEqual(placing["player_ships_remaining"], 5)
        self.assertEqual(placing["enemy_ships_remaining"], 5)
        self.assertIsNone(placing["last_shot"])

        game.advance(data, {"action": "start"}, rng)
        hit = enemy_cells(data)[0]
        fire(game, data, rng, *hit)
        playing = game.scene_details(game.public(data))
        self.assertEqual(playing["shots"], 1)
        self.assertEqual(playing["hits"], 1)
        self.assertEqual(playing["accuracy"], 100)
        self.assertTrue(playing["last_shot"]["hit"])
        self.assertEqual(playing["last_shot"]["coord"], coord_text(*hit))
        self.assertEqual(playing["next"], "human")
        self.assertIn("轮到你开炮", playing["summary"])
        self.assertTrue(set(playing) >= {"status", "stage", "outcome", "summary", "shots", "hits"})
        json.dumps(playing, ensure_ascii=False, allow_nan=False)

        game.concede(data)
        ended = game.scene_details(game.public(data))
        self.assertTrue(ended["finished"])
        self.assertEqual(ended["outcome"], "bot_won")
        self.assertIn("认输", ended["summary"])
        self.assertEqual(ended["status"], "bot_won")

    def test_scene_details_win_and_stop_wording(self):
        game, data, rng = battle_with_misses(405, 0)
        win_by_sinking(game, data, rng)
        scene = game.scene_details(game.public(data))
        self.assertEqual(scene["outcome"], "user_won")
        self.assertEqual(scene["best_shots"], 14)
        self.assertTrue(scene["new_best_shots"])
        self.assertIn("获胜", scene["summary"])
        self.assertIn("14", scene["summary"])

        game2, data2, rng2 = make_game(406, started=True)
        fire(game2, data2, rng2, *water_cells(data2)[0])
        game2.advance(data2, {"action": "stop"}, rng2)
        scene2 = game2.scene_details(game2.public(data2))
        self.assertEqual(scene2["outcome"], "stopped")
        self.assertIn("放弃", scene2["summary"])
        self.assertIn("不算胜负", scene2["summary"])
        self.assertFalse(scene2["new_best_shots"])

    def test_scene_details_reject_empty_or_broken_views(self):
        game = BattleshipGame()
        for broken in (None, [], "x", {}, 42):
            self.assertIsNone(game.scene_details(broken))
        scene = game.scene_details({"status": "user_won", "outcome": "user_won", "finished": True,
                                    "best_shots": "junk", "last_shot": {"row": "x", "col": 1}})
        self.assertIsInstance(scene, dict)
        self.assertIsNone(scene["best_shots"])
        self.assertIsNone(scene["last_shot"])
        self.assertIn("summary", scene)
        json.dumps(scene, ensure_ascii=False)

    def test_scene_details_never_reveal_unhit_enemy_cells(self):
        game, data, rng = make_game(407, started=True)
        fire(game, data, rng, *enemy_cells(data)[0])
        view = game.public(data)
        scene = game.scene_details(view)
        text = json.dumps(scene, ensure_ascii=False)
        unrevealed = set(enemy_cells(data)) - {(data["player_log"][0]["row"], data["player_log"][0]["col"])}
        for r, c in unrevealed:
            self.assertNotIn(coord_text(r, c), text)

    def test_committed_scene_bridge_for_solo_and_party(self):
        from astrbot_plugin_play_together.framework import committed_scene
        game, data, rng = battle_with_misses(408, 0)
        win_by_sinking(game, data, rng)
        view = game.public(data)
        solo = committed_scene({"game": "battleship", "phase": "finished", "outcome": "user_won",
                                "view": view}, {"battleship": game})
        self.assertIsNotNone(solo)
        self.assertEqual(solo["game"], "海战棋")
        self.assertEqual(solo["outcome"], "user_won")
        self.assertEqual(solo["result"], "用户获胜")
        self.assertIn("summary", solo)
        self.assertEqual(solo["best_shots"], 14)

        party = committed_scene({"game": "battleship", "phase": "finished", "outcome": "user_won",
                                 "view": view, "party": True,
                                 "seats": [{"seat": 0, "name": "阿明"}, {"seat": 1, "name": "小月"}]},
                                {"battleship": game})
        self.assertTrue(party["party"])
        self.assertEqual(party["result"], "好友队获胜")
        self.assertIn("好友队（阿明、小月）", party["player_roles"]["human"])
        self.assertNotIn("你（AI伙伴）", json.dumps(party, ensure_ascii=False))


# ==========================================================================
# abandon(): shell "放弃本局" / idle expiry — stopped, never a loss
# ==========================================================================
class AbandonTests(unittest.TestCase):
    def _midgame(self, seed=701, best=21):
        game, data, rng = make_game(seed, started=True)
        data["best_shots"] = best
        fire(game, data, rng, *enemy_cells(data)[0])        # a public hit
        fire(game, data, rng, *water_cells(data)[0])        # a miss → AI turn
        ai_play(game, data, rng)
        # make sure there is also an AI shot to clear
        while data["next"] == "human" and data["status"] == "playing" and len(data["ai_log"]) < 2:
            fire(game, data, rng, *water_cells(data)[0])
            ai_play(game, data, rng)
        return game, data, rng

    def test_abandon_freezes_the_board_as_stopped_without_any_result(self):
        game, data, rng = self._midgame()
        before_view = game.public(data)
        self.assertFalse(before_view["finished"])
        self.assertIsNotNone(before_view["last_shot"])
        self.assertIsNotNone(before_view["last_ai_shot"])
        before = copy.deepcopy(data)
        logs = (copy.deepcopy(data["player_log"]), copy.deepcopy(data["ai_log"]))
        turn = game.abandon(data)
        self.assertIsInstance(turn, Turn)
        self.assertTrue(turn.finished)
        self.assertTrue(turn.generated)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("不算胜负", turn.facts)
        self.assertIn("不记负场", turn.facts)
        self.assertIn("再来一局", turn.facts)
        for banned in ("伙伴获胜", "你赢了", "你输了", "认输"):
            self.assertNotIn(banned, turn.facts)
        self.assertEqual((data["status"], data["outcome"], data["next"]), ("stopped", "stopped", "finished"))
        self.assertEqual(data["end_reason"], "abandoned")
        self.assertEqual(data["best_shots"], 21)
        self.assertFalse(data["new_best_shots"])
        self.assertEqual((data["player_log"], data["ai_log"]), logs, "棋盘/弹着记录要留给冻结的局面")
        self.assertEqual(data["event_seq"], before["event_seq"] + 1)
        self.assertEqual(data["last_event"], {"seq": data["event_seq"], "type": "abandon",
                                              "actor": "system", "outcome": "stopped"})

        view = game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual((view["status"], view["outcome"], view["next"], view["turn"]),
                         ("stopped", "stopped", "finished", "finished"))
        self.assertEqual(view["end_reason"], "abandoned")
        self.assertNotIn(view["outcome"], ("user_won", "bot_won"))
        self.assertFalse(view["new_best_shots"])
        self.assertEqual(view["best_shots"], 21)
        # frozen board & stats are kept ...
        self.assertEqual(view["shots"], before_view["shots"])
        self.assertEqual(view["hits"], before_view["hits"])
        self.assertEqual(view["ai_shots"], before_view["ai_shots"])
        self.assertEqual(view["my_board"], before_view["my_board"])
        self.assertEqual(view["enemy_board"], before_view["enemy_board"])
        self.assertEqual(view["my_fleet"], before_view["my_fleet"])
        self.assertEqual(view["enemy_fleet"], before_view["enemy_fleet"])
        # ... but misleading "last shot"/streak highlights are cleared
        self.assertIsNone(view["last_shot"])
        self.assertIsNone(view["last_ai_shot"])
        self.assertEqual((view["streak"], view["ai_streak"]), (0, 0))
        self.assertEqual(view["last_event"]["type"], "abandon")
        self.assertEqual(view["last_event"]["actor"], "system")
        self.assertNotIn("row", view["last_event"])
        self.assertNotIn("col", view["last_event"])
        self.assertIn("放下", view["hint"])
        self.assertIn("再来一局", view["hint"])
        self.assertEqual(set(view), set(PUBLIC_KEYS))
        json.dumps(view, ensure_ascii=False, allow_nan=False)
        self.assertIsNone(game.ai_delay(data))

    def test_abandoned_scene_details_are_neutral(self):
        game, data, _ = self._midgame(seed=702)
        game.abandon(data)
        scene = game.scene_details(game.public(data))
        self.assertEqual(scene["outcome"], "stopped")
        self.assertEqual(scene["status"], "stopped")
        self.assertTrue(scene["finished"])
        self.assertTrue(scene["next"] == "finished")
        self.assertIn("放弃", scene["summary"])
        self.assertIn("不算胜负", scene["summary"])
        for banned in ("获胜", "落败", "失败", "认输"):
            self.assertNotIn(banned, scene["summary"])
        self.assertIsNone(scene["last_shot"])
        self.assertIsNone(scene["last_ai_shot"])
        self.assertFalse(scene["new_best_shots"])
        self.assertEqual(scene["best_shots"], 21)
        # the opening for an abandoned game is neutral as well
        opened = game.opening(data)
        self.assertTrue(opened.finished)
        self.assertEqual(opened.outcome, "stopped")
        self.assertIn("放下", opened.facts)
        self.assertNotIn("获胜", opened.facts)
        self.assertNotIn("伙伴获胜", opened.facts)

    def test_abandon_is_idempotent_and_never_overwrites_a_real_result(self):
        game, data, _ = self._midgame(seed=703)
        game.abandon(data)
        frozen = copy.deepcopy(data)
        again = game.abandon(data)
        self.assertTrue(again.finished)
        self.assertEqual(again.outcome, "stopped")
        self.assertEqual(data, frozen, "重复放弃不应再改动状态")
        # a win stays a win
        game2, data2, rng2 = battle_with_misses(704, 0)
        win_by_sinking(game2, data2, rng2)
        frozen2 = copy.deepcopy(data2)
        late = game2.abandon(data2)
        self.assertTrue(late.finished)
        self.assertEqual(late.outcome, "user_won")
        self.assertEqual(data2, frozen2)
        self.assertEqual(game2.public(data2)["outcome"], "user_won")
        self.assertTrue(game2.public(data2)["new_best_shots"])
        # a forfeit stays bot_won / conceded
        game3, data3, rng3 = make_game(705, started=True)
        game3.concede(data3)
        frozen3 = copy.deepcopy(data3)
        late3 = game3.abandon(data3)
        self.assertEqual(late3.outcome, "bot_won")
        self.assertEqual(data3, frozen3)
        self.assertEqual(data3["end_reason"], "conceded")
        self.assertFalse(game3.public(data3)["new_best_shots"])
        # a bot win stays bot_won / fleet_lost
        game4, data4, rng4 = make_game(706, started=True)
        own = own_cells(data4)
        last = own[-1]
        data4["ai_log"] = [{"row": r, "col": c} for r, c in WATER if (r, c) != last]
        data4["next"] = "ai"
        data4["event_seq"] = len(data4["ai_log"])
        data4["last_event"] = {"seq": data4["event_seq"], "type": "ai_fire", "actor": "ai",
                               "row": 0, "col": 0, "coord": "A1", "hit": False, "sunk": False}
        ai_play(game4, data4, rng4)
        self.assertEqual(data4["outcome"], "bot_won")
        frozen4 = copy.deepcopy(data4)
        late4 = game4.abandon(data4)
        self.assertEqual(late4.outcome, "bot_won")
        self.assertEqual(data4, frozen4)

    def test_abandon_during_placing(self):
        game, data, _ = make_game(707)
        data["best_shots"] = 19
        turn = game.abandon(data)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertIn("不算胜负", turn.facts)
        self.assertEqual((data["stage"], data["status"], data["outcome"], data["next"]),
                         ("placing", "stopped", "stopped", "finished"))
        self.assertEqual(data["end_reason"], "abandoned")
        view = game.public(data)
        self.assertTrue(view["finished"])
        self.assertEqual((view["outcome"], view["end_reason"], view["stage"]), ("stopped", "abandoned", "placing"))
        self.assertEqual(view["best_shots"], 19)
        self.assertIsNone(view["last_shot"])
        self.assertIsNone(view["last_ai_shot"])
        self.assertEqual(view["last_event"]["type"], "abandon")
        self.assertIsNone(game.ai_delay(data))

    def test_stop_action_goes_through_the_abandon_path(self):
        game, data, rng = self._midgame(seed=708)
        turn = game.advance(data, {"action": "stop"}, rng)
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "stopped")
        self.assertEqual(data["end_reason"], "abandoned")
        self.assertEqual(data["last_event"]["type"], "abandon")
        self.assertIn("不算胜负", turn.facts)
        view = game.public(data)
        self.assertEqual((view["status"], view["outcome"], view["next"]), ("stopped", "stopped", "finished"))
        self.assertIsNone(view["last_shot"])
        self.assertIsNone(view["last_ai_shot"])
        self.assertEqual(view["streak"], 0)

    def test_abandon_on_malformed_data_is_safe(self):
        game = BattleshipGame()
        for broken in (None, [], "x", 42, {}, {"stage": "battle", "status": "playing", "next": "human"}):
            before = copy.deepcopy(broken)
            turn = game.abandon(broken)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.finished)
            self.assertEqual(turn.outcome, "stopped")
            self.assertTrue(turn.facts.strip())
            self.assertEqual(broken, before)

    def test_shell_settle_prefers_abandon_when_state_supports_it(self):
        import inspect
        source = inspect.getsource(state_module._settle_stopped_room)
        if "abandon" not in source:
            self.skipTest("lead 尚未在 state._settle_stopped_room 接入 abandon（集成后自动生效）")
        game, data, _ = self._midgame(seed=709)
        room = SimpleNamespace(data=data, game="battleship")
        state_module._settle_stopped_room(room, {"battleship": game})
        self.assertEqual((data["status"], data["outcome"], data["next"]), ("stopped", "stopped", "finished"))
        self.assertEqual(data["end_reason"], "abandoned")
        self.assertEqual(data["last_event"]["type"], "abandon")
        self.assertEqual(game.public(data)["outcome"], "stopped")
        # A legacy game without abandon keeps using concede.
        class Legacy:
            called = 0

            def concede(self, state):
                self.called += 1
                state["legacy"] = True

        legacy_data = {}
        legacy_room = SimpleNamespace(data=legacy_data, game="legacy")
        legacy = Legacy()
        state_module._settle_stopped_room(legacy_room, {"legacy": legacy})
        self.assertEqual(legacy.called, 1)
        self.assertEqual(legacy_data, {"legacy": True})

    def test_result_wording_is_distinct_between_concede_and_abandon(self):
        game, data, rng = make_game(710, started=True)
        game.concede(data)
        conceded = game.public(data)
        self.assertEqual((conceded["outcome"], conceded["end_reason"]), ("bot_won", "conceded"))
        game2, data2, _ = make_game(711, started=True)
        game2.abandon(data2)
        abandoned = game2.public(data2)
        self.assertEqual((abandoned["outcome"], abandoned["end_reason"]), ("stopped", "abandoned"))
        # concede is a loss: its message names the companion as winner; abandon never does.
        self.assertIn("伙伴获胜", game._result_line(data))
        self.assertNotIn("伙伴获胜", game2._result_line(data2))
        self.assertNotIn("获胜", game2._result_line(data2))
        self.assertIn("不算胜负", game2._result_line(data2))


# ==========================================================================
# Damaged inputs
# ==========================================================================
class RobustnessTests(unittest.TestCase):
    def _broken_states(self, game, data):
        cases = [None, [], "x", 42, {}, {"stage": "placing"}, {"stage": "battle"},
                 {"stage": "battle", "status": "playing", "next": "human"}]
        d = copy.deepcopy(data)
        d["my_ships"] = "nope"
        cases.append(d)
        d = copy.deepcopy(data)
        d["enemy_ships"] = copy.deepcopy(data["enemy_ships"])[:-1]
        cases.append(d)
        d = copy.deepcopy(data)
        d["enemy_ships"][0]["cells"] = [[0, 0], [0, 1], [0, 2], [1, 3]]  # not straight
        cases.append(d)
        d = copy.deepcopy(data)
        d["enemy_ships"][0]["cells"] = [[0, 0], [0, 1], [0, 2], [0, 2]]  # duplicate
        cases.append(d)
        d = copy.deepcopy(data)
        d["enemy_ships"][0]["cells"] = [[0, 6], [0, 7], [0, 8], [0, 9]]  # out of bounds
        cases.append(d)
        d = copy.deepcopy(data)
        d["enemy_ships"][1]["cells"] = copy.deepcopy(data["enemy_ships"][0]["cells"][:3])  # overlap
        cases.append(d)
        d = copy.deepcopy(data)
        d["enemy_ships"][0]["cells"] = [[True, 0], [False, 1], [0, 2], [0, 3]]  # bool "ints"
        cases.append(d)
        d = copy.deepcopy(data)
        d["player_log"] = "bad"
        cases.append(d)
        d = copy.deepcopy(data)
        d["player_log"] = [{"row": 0, "col": 0}, {"row": 0, "col": 0}]
        cases.append(d)
        d = copy.deepcopy(data)
        d["player_log"] = [{"row": 9, "col": 0}]
        cases.append(d)
        d = copy.deepcopy(data)
        d["ai_log"] = [{"row": "1", "col": 2}]
        cases.append(d)
        d = copy.deepcopy(data)
        d["event_seq"] = -1
        cases.append(d)
        d = copy.deepcopy(data)
        d["event_seq"] = True
        cases.append(d)
        d = copy.deepcopy(data)
        d["last_event"] = "broken"
        cases.append(d)
        d = copy.deepcopy(data)
        d["best_shots"] = "fast"
        cases.append(d)
        d = copy.deepcopy(data)
        d["new_best_shots"] = "yes"
        cases.append(d)
        d = copy.deepcopy(data)
        d["stage"] = "lobby"
        cases.append(d)
        d = copy.deepcopy(data)
        d["status"] = "draw"
        cases.append(d)
        d = copy.deepcopy(data)
        d["next"] = "nobody"
        cases.append(d)
        d = copy.deepcopy(data)
        d["outcome"] = "draw"
        cases.append(d)
        return cases

    def test_public_falls_back_safely_for_every_broken_state(self):
        game, data, _ = make_game(501, started=True)
        for broken in self._broken_states(game, data):
            before = copy.deepcopy(broken)
            view = game.public(broken)
            self.assertIsInstance(view, dict)
            self.assertEqual(set(view), set(PUBLIC_KEYS))
            self.assertTrue(view["finished"], f"损坏状态应给出已结束的安全视图: {str(broken)[:80]}")
            self.assertEqual(view["outcome"], "stopped")
            self.assertEqual(view["next"], "finished")
            self.assertEqual(view["status"], "stopped")
            self.assertFalse(view["new_best_shots"])
            json.dumps(view, ensure_ascii=False, allow_nan=False)
            self.assertEqual(broken, before, "public 不得改动损坏的输入")
            # fallback view still satisfies board/fleet shape invariants
            self.assertEqual(len(view["my_board"]), SIZE)
            self.assertTrue(all(len(row) == SIZE for row in view["my_board"] + view["enemy_board"]))
            self.assertIsNotNone(valid_layout(view["my_fleet"]))
            self.assertEqual(len(view["enemy_fleet"]), 5)

    def test_public_fallback_salvages_a_valid_best_and_is_deterministic(self):
        game = BattleshipGame()
        view = game.public({"best_shots": 22, "enemy_ships": "broken"})
        self.assertEqual(view["best_shots"], 22)
        self.assertTrue(view["finished"])
        self.assertEqual(view, game.public({"best_shots": 22, "enemy_ships": "broken"}))
        bad_best = game.public({"best_shots": "22", "enemy_ships": "broken"})
        self.assertIsNone(bad_best["best_shots"])

    def test_mutating_actions_on_broken_states_are_harmless(self):
        game, data, rng = make_game(502, started=True)
        for broken in self._broken_states(game, data):
            before = copy.deepcopy(broken)
            for payload in ({"action": "start"}, {"action": "reroll"}, {"action": "fire", "row": 0, "col": 0},
                            {"action": "concede"}, {"action": "stop"}, "junk"):
                turn = game.advance(broken, payload, rng)
                self.assertIsInstance(turn, Turn)
                self.assertTrue(turn.facts.strip())
            turn = game.hint(broken)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts.strip())
            turn = game.concede(broken)
            self.assertIsInstance(turn, Turn)
            self.assertTrue(turn.facts.strip())
            self.assertIsNone(game.ai_delay(broken))
            ai_turn = asyncio.run(game.ai_turn(broken, rng, None))
            self.assertIsInstance(ai_turn, Turn)
            opened = game.opening(broken)
            self.assertIsInstance(opened, Turn)
            self.assertTrue(opened.facts.strip())
            self.assertIsInstance(game.instructions(broken), str)
            self.assertTrue(game.instructions(broken).strip())
            self.assertIsInstance(game.describe_action(broken, "junk"), str)
            self.assertEqual(broken, before, "损坏状态在操作后必须保持原样")
            json.dumps(game.public(broken), ensure_ascii=False)

    def test_public_fallback_ignores_non_json_values(self):
        game = BattleshipGame()
        for weird in ({"best_shots": float("nan")}, {"enemy_ships": object()}, {"my_ships": {1: 2}}):
            view = game.public(weird)
            dumped = json.dumps(view, ensure_ascii=False, allow_nan=False)
            self.assertEqual(json.loads(dumped), view)
            self.assertTrue(view["finished"])

    def test_advance_with_rng_none_is_safe_for_non_random_actions(self):
        game, data, _ = make_game(503, started=True)
        self.assertFalse(game.advance(data, {"action": "start"}, None).finished)
        cell = enemy_cells(data)[0]
        self.assertFalse(game.advance(data, {"action": "fire", "row": cell[0], "col": cell[1]}, None).finished)
        self.assertTrue(game.advance(data, {"action": "concede"}, None).finished)


# ==========================================================================
# Full-game invariants
# ==========================================================================
class FullGameTests(unittest.TestCase):
    def _play(self, seed):
        game = BattleshipGame()
        rng = random.Random(1000 + seed)
        data = game.start({}, rng)
        game.advance(data, {"action": "start"}, rng)
        guard = 0
        while guard < 400:
            guard += 1
            view = game.public(data)
            self.assertEqual(set(view), set(PUBLIC_KEYS))
            self.assertFalse(view["finished"] and view["next"] != "finished")
            if view["finished"]:
                return game, data, rng, view
            if data["next"] == "human":
                self.assertEqual(view["next"], "human")
                cell = public_choose(view)
                self.assertIsNotNone(cell)
                turn = fire(game, data, rng, *cell)
                view2 = game.public(data)
                if turn.finished:
                    self.assertEqual(turn.outcome, "user_won")
                    self.assertTrue(view2["finished"])
                elif turn.outcome == "":
                    self.assertEqual(view2["next"], "human" if view2["last_shot"]["hit"] else "ai")
                    if view2["last_shot"]["hit"]:
                        self.assertGreaterEqual(view2["streak"], 1)
            else:
                self.assertEqual(view["next"], "ai")
                self.assertIsNotNone(game.ai_delay(data))
                turn = ai_play(game, data, rng)
                view2 = game.public(data)
                if turn.finished:
                    self.assertEqual(turn.outcome, "bot_won")
                    self.assertEqual(view2["next"], "finished")
                else:
                    self.assertEqual(view2["next"], "ai" if view2["last_ai_shot"]["hit"] else "human")
                    self.assertTrue(turn.facts.strip())
            # per-step invariants
            view = game.public(data)
            self.assertTrue(all(view["enemy_board"][r][c] == ENEMY_UNKNOWN for r, c in water_cells(data)))
            self.assertEqual(json.loads(json.dumps(view, ensure_ascii=False)), view)
        self.fail(f"seed {seed} 的对局没有在 400 步内结束")

    def test_full_games_reach_both_outcomes_with_consistent_state(self):
        outcomes = {}
        for seed in range(8):
            game, data, rng, view = self._play(seed)
            outcomes[view["outcome"]] = outcomes.get(view["outcome"], 0) + 1
            self.assertTrue(view["finished"])
            self.assertEqual(view["next"], "finished")
            self.assertIn(view["outcome"], (STATUS_USER_WON, STATUS_BOT_WON))
            self.assertIn(view["end_reason"], ("fleet_destroyed", "fleet_lost"))
            if view["outcome"] == "user_won":
                self.assertEqual(view["enemy_remaining_ships"], 0)
                self.assertEqual(view["enemy_remaining_cells"], 0)
                self.assertEqual(view["hits"], 14)
                self.assertEqual(view["best_shots"], view["shots"])
                self.assertTrue(view["new_best_shots"])
                self.assertEqual(view["end_reason"], "fleet_destroyed")
                self.assertEqual(sum(1 for s in view["enemy_fleet"] if s["sunk"]), 5)
                self.assertTrue(all("cells" in s for s in view["enemy_fleet"]))
            else:
                self.assertEqual(view["my_remaining_ships"], 0)
                self.assertEqual(view["my_remaining_cells"], 0)
                self.assertEqual(view["ai_hits"], 14)
                self.assertIsNone(view["best_shots"])
                self.assertFalse(view["new_best_shots"])
                self.assertEqual(view["end_reason"], "fleet_lost")
                self.assertEqual(sum(1 for s in view["my_fleet"] if s["sunk"]), 5)
                self.assertTrue(all("cells" not in s for s in view["enemy_fleet"] if not s["sunk"]))
            self.assertEqual(view["last_event"]["outcome"], view["outcome"])
            self.assertEqual(view["last_event"]["seq"], data["event_seq"])
            self.assertEqual(view["last_event"]["actor"], "human" if view["outcome"] == "user_won" else "ai")
            self.assertIsNone(game.ai_delay(data))
            # both repeatable terminal calls keep the exact state
            frozen = copy.deepcopy(data)
            self.assertEqual(game.concede(data).outcome, view["outcome"])
            self.assertIsInstance(game.hint(data), Turn)
            self.assertEqual(data, frozen)
        self.assertGreaterEqual(outcomes.get("user_won", 0), 1, outcomes)
        self.assertGreaterEqual(outcomes.get("bot_won", 0), 1, outcomes)

    def test_sequential_games_best_record_flows_through_restart(self):
        game = BattleshipGame()
        rng = random.Random(555)
        data = game.start({}, rng)
        game.advance(data, {"action": "start"}, rng)
        previous = {}
        wins = 0
        for round_index in range(3):
            guard = 0
            while guard < 400:
                guard += 1
                view = game.public(data)
                if view["finished"]:
                    break
                if data["next"] == "human":
                    fire(game, data, rng, *public_choose(view))
                else:
                    ai_play(game, data, rng)
            view = game.public(data)
            if view["outcome"] == "user_won":
                wins += 1
                self.assertIsNotNone(view["best_shots"])
                self.assertEqual(view["best_shots"], view["shots"])
                self.assertTrue(view["new_best_shots"])
                previous = view
            data = game.restart({}, rng, view)
            fresh = game.public(data)
            self.assertEqual(fresh["best_shots"], previous.get("best_shots"))
            self.assertFalse(fresh["new_best_shots"])
            self.assertEqual((fresh["stage"], fresh["shots"]), ("placing", 0))
            game.advance(data, {"action": "start"}, rng)
        self.assertGreaterEqual(wins, 0, "仅验证流程；具体胜负由种子决定")

    def test_party_style_shared_side_follows_the_same_contract(self):
        """Party data is just solo data: every member acts on next=='human'."""
        game, data, rng = make_game(601, started=True)
        self.assertNotIn("pvp", game.public(data))
        self.assertNotIn("party", game.public(data))
        # next == "ai" → the shell blocks party moves and schedules ai_turn.
        fire(game, data, rng, *water_cells(data)[0])
        view = game.public(data)
        self.assertEqual(view["next"], "ai")
        self.assertIsNotNone(game.ai_delay(data))
        frozen = copy.deepcopy(data)
        blocked = fire(game, data, rng, *enemy_cells(data)[0])
        self.assertFalse(blocked.finished)
        self.assertEqual(data, frozen, "next=='ai' 时任何人的开炮都必须被拒绝")
        # after the AI resolves, the team shares the same board & totals again
        ai_play(game, data, rng)
        view = game.public(data)
        self.assertIn(view["next"], ("human", "ai"))
        if view["next"] == "human":
            self.assertIsNone(game.ai_delay(data))
            self.assertEqual(view["shots"], 1)
            self.assertGreaterEqual(view["ai_shots"], 1)

    def test_no_external_network_or_model_dependencies_in_engine(self):
        source = (ROOT / "battleship.py").read_text(encoding="utf-8")
        for banned in ("import requests", "import httpx", "urllib", "openai", "aiohttp"):
            self.assertNotIn(banned, source)
        self.assertNotIn("companion_speech = True", source)


if __name__ == "__main__":
    unittest.main()
