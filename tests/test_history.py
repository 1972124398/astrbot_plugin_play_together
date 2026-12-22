"""Tests for the personal 对局手账 (bounded recent-match history)."""

import json
import random
import sys
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.games import GAMES  # noqa: E402
from astrbot_plugin_play_together.state import (  # noqa: E402
    HISTORY_LIMIT,
    PlayState,
    Room,
    Target,
    WebAccess,
    history_for,
    normalize_history_entry,
)


def make_room(game="number", *, mode="solo", player_id="p1", outcome="user_won",
              seats=None, uid="room-1", data=None, now=100.0, origin="origin"):
    return Room(
        scope="scope", origin=origin, game=game, phase="playing", updated=now,
        expires=now + 3600, uid=uid, player_id=player_id, player_name="玩家",
        data=GAMES[game].start({}, random.Random(7)) if data is None else data,
        outcome=outcome, mode=mode, seats=seats or [],
    )


def seats(count):
    return [{"seat": index, "player_id": f"p{index + 1}", "name": f"玩家{index + 1}"}
            for index in range(count)]


class HistoryRecordingTests(unittest.TestCase):
    def test_solo_win_loss_draw_and_completed_are_recorded_newest_first(self):
        state = PlayState()
        for index, outcome in enumerate(("user_won", "bot_won", "draw", "story_finished")):
            state.finish(make_room(uid=f"r{index}", outcome=outcome), "结果", 100 + index, GAMES)
        rows = history_for(state.targets["origin"], "p1")
        self.assertEqual([row["result"] for row in rows], ["completed", "draw", "loss", "win"])
        self.assertEqual([row["time"] for row in rows], [103, 102, 101, 100])
        self.assertEqual([row["mode"] for row in rows], ["solo"] * 4)
        self.assertEqual([row["players"] for row in rows], [1] * 4)
        self.assertEqual([row["game"] for row in rows], ["number"] * 4)
        self.assertEqual(rows[0]["outcome"], "story_finished")
        self.assertEqual(rows[1]["outcome"], "draw")

    def test_abandoned_empty_and_unknown_endings_leave_no_history(self):
        state = PlayState()
        for index, outcome in enumerate(("stopped", "", "something_new")):
            state.finish(make_room(uid=f"r{index}", outcome=outcome), "收好", 100 + index, GAMES)
        self.assertEqual(state.targets["origin"].game_history, {})
        self.assertEqual(state.targets["origin"].game_records, {})
        self.assertEqual(history_for(state.targets["origin"], "p1"), [])

    def test_repeated_or_already_recorded_finish_never_duplicates_history(self):
        state = PlayState()
        room = make_room(outcome="user_won")
        state.finish(room, "赢", 150, GAMES)
        state.finish(room, "赢", 151, GAMES)
        rows = history_for(state.targets["origin"], "p1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["time"], 150)

        # A retained legacy room with recorded=True but no ledger row cannot
        # backfill or duplicate on a later retry.
        old = make_room(uid="old", outcome="user_won")
        old.recorded = True
        state.finish(old, "赢", 160, GAMES)
        self.assertEqual(len(history_for(state.targets["origin"], "p1")), 1)

    def test_pvp_history_is_mirrored_per_seat_while_records_stay_absolute(self):
        state = PlayState()
        state.finish(make_room(mode="pvp", player_id="p1", seats=seats(2), outcome="user_won",
                               uid="pvp1"), "甲赢", 200, GAMES)
        target = state.targets["origin"]
        first = history_for(target, "p1")[0]
        second = history_for(target, "p2")[0]
        self.assertEqual((first["result"], first["outcome"], first["mode"], first["players"]),
                         ("win", "user_won", "pvp", 2))
        self.assertEqual((second["result"], second["outcome"], second["mode"], second["players"]),
                         ("loss", "bot_won", "pvp", 2))
        # The aggregate records still use seat-0's absolute outcome.
        self.assertEqual(target.game_records["p1"]["number"]["wins"], 1)
        self.assertEqual(target.game_records["p2"]["number"]["losses"], 1)
        self.assertEqual(target.game_records["p1"]["number"]["pvp_wins"], 1)
        self.assertEqual(target.game_records["p2"]["number"]["pvp_losses"], 1)

        state.finish(make_room(mode="pvp", player_id="p1", seats=seats(2), outcome="bot_won",
                               uid="pvp2"), "乙赢", 201, GAMES)
        self.assertEqual(history_for(target, "p1")[0]["result"], "loss")
        self.assertEqual(history_for(target, "p2")[0]["result"], "win")

        state.finish(make_room(mode="pvp", player_id="p1", seats=seats(2), outcome="draw",
                               uid="pvp3"), "和棋", 202, GAMES)
        self.assertEqual(history_for(target, "p1")[0]["result"], "draw")
        self.assertEqual(history_for(target, "p2")[0]["result"], "draw")
        self.assertEqual(history_for(target, "p2")[0]["outcome"], "draw")

    def test_party_history_is_shared_by_all_four_seats_and_spectators_never_appear(self):
        state = PlayState()
        state.finish(make_room(mode="party", player_id="p1", seats=seats(4), outcome="puzzle_win",
                               uid="party1"), "完成", 300, GAMES)
        target = state.targets["origin"]
        for index in range(4):
            rows = history_for(target, f"p{index + 1}")
            self.assertEqual(len(rows), 1, index)
            self.assertEqual(rows[0]["mode"], "party")
            self.assertEqual(rows[0]["result"], "win")
            self.assertEqual(rows[0]["outcome"], "puzzle_win")
            self.assertEqual(rows[0]["players"], 4)
            self.assertEqual(target.game_records[f"p{index + 1}"]["number"]["party_wins"], 1)
        self.assertEqual(history_for(target, "watcher"), [])

    def test_stopped_party_or_pvp_never_creates_history(self):
        state = PlayState()
        state.finish(make_room(mode="pvp", seats=seats(2), outcome="stopped", uid="a"), "停", 10, GAMES)
        state.finish(make_room(mode="party", seats=seats(3), outcome="stopped", uid="b"), "停", 11, GAMES)
        self.assertEqual(state.targets["origin"].game_history, {})

    def test_history_is_bounded_and_newest_wins_when_trimmed(self):
        state = PlayState()
        for index in range(HISTORY_LIMIT + 7):
            state.finish(make_room(uid=f"r{index}", outcome="user_won"), "赢", 1000 + index, GAMES)
        rows = history_for(state.targets["origin"], "p1")
        self.assertEqual(len(rows), HISTORY_LIMIT)
        self.assertEqual(rows[0]["time"], 1000 + HISTORY_LIMIT + 6)
        self.assertEqual(rows[-1]["time"], 1000 + 7)
        self.assertEqual(len(state.targets["origin"].game_history["p1"]), HISTORY_LIMIT)

    def test_history_survives_asdict_roundtrip_and_legacy_targets_load_empty(self):
        state = PlayState()
        state.finish(make_room(outcome="user_won"), "赢", 150, GAMES)
        restored = PlayState.from_dict(json.loads(json.dumps(asdict(state))))
        self.assertEqual(history_for(restored.targets["origin"], "p1"),
                         history_for(state.targets["origin"], "p1"))
        legacy = PlayState.from_dict({"targets": {"legacy": {"last_game": "number"}}})
        self.assertEqual(legacy.targets["legacy"].game_history, {})
        self.assertEqual(history_for(legacy.targets["legacy"], "p1"), [])

    def test_bad_now_and_bad_target_shapes_do_not_break_finish(self):
        state = PlayState()
        for index, now in enumerate((None, "bad", float("nan"), -5, float("inf"))):
            state.finish(make_room(uid=f"r{index}", outcome="user_won"), "赢", now, GAMES)
        rows = history_for(state.targets["origin"], "p1")
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row["time"] == 0 for row in rows))

        target = Target()
        target.game_history = ["not", "a", "dict"]
        self.assertEqual(history_for(target, "p1"), [])
        state.targets["broken"] = target
        state.finish(make_room(origin="broken", uid="r-bad", outcome="user_won"), "赢", 20, GAMES)
        # The broken origin still got a clean mapping after the finish path.
        self.assertEqual(len(history_for(target, "p1")), 1)


class HistorySanitizingTests(unittest.TestCase):
    def test_normalize_history_entry_accepts_only_safe_shapes(self):
        good = normalize_history_entry({"game": "number", "mode": "solo", "result": "win",
                                        "outcome": "user_won", "time": 123.9, "players": 1})
        self.assertEqual(good, {"game": "number", "mode": "solo", "result": "win",
                                "outcome": "user_won", "time": 123, "players": 1})
        self.assertIsNone(normalize_history_entry(None))
        self.assertIsNone(normalize_history_entry([]))
        self.assertIsNone(normalize_history_entry({"game": "", "mode": "solo", "result": "win"}))
        self.assertIsNone(normalize_history_entry({"game": "number", "mode": "pvp2", "result": "win"}))
        self.assertIsNone(normalize_history_entry({"game": "number", "mode": "solo", "result": "wins"}))
        self.assertIsNone(normalize_history_entry({"game": 7, "mode": "solo", "result": "win"}))
        # Unknown time/player counts normalize instead of dropping a usable row.
        clean = normalize_history_entry({"game": "number", "mode": "party", "result": "completed",
                                         "time": "yesterday", "players": 99, "outcome": 5})
        self.assertEqual(clean, {"game": "number", "mode": "party", "result": "completed",
                                 "outcome": "", "time": 0, "players": 2})

    def test_history_for_filters_corrupt_rows_rounds_and_aliases_nothing(self):
        target = Target()
        target.game_history = {
            "p1": [
                {"game": "number", "mode": "solo", "result": "win", "time": 10},
                "garbage",
                {"game": "number", "mode": "solo", "result": "win", "time": 30, "players": 1},
                {"game": {"secret": 1}, "mode": "solo", "result": "win"},
                {"game": "number", "mode": "solo", "result": "loss", "time": 20},
            ],
            "p2": [{"game": "number", "mode": "solo", "result": "win", "time": 5}],
        }
        rows = history_for(target, "p1")
        self.assertEqual([row["time"] for row in rows], [30, 20, 10])
        self.assertEqual([row["result"] for row in rows], ["win", "loss", "win"])
        self.assertEqual(history_for(target, "p2")[0]["time"], 5)
        self.assertEqual(history_for(target, "nobody"), [])
        self.assertEqual(history_for(target, None), [])
        self.assertEqual(history_for(None, "p1"), [])
        # Returned rows must be fresh copies, never aliases of the save.
        rows[0]["game"] = "mutated"
        self.assertEqual(history_for(target, "p1")[0]["game"], "number")

    def test_history_for_breaks_same_timestamp_ties_newest_inserted_first(self):
        target = Target()
        target.game_history = {"p1": [
            {"game": "number", "mode": "solo", "result": "win", "time": 50, "outcome": "first"},
            {"game": "number", "mode": "solo", "result": "loss", "time": 50, "outcome": "second"},
        ]}
        rows = history_for(target, "p1")
        self.assertEqual([row["outcome"] for row in rows], ["second", "first"])


class WebHistoryTests(unittest.TestCase):
    def _service(self, state):
        from astrbot_plugin_play_together.web_service import WebService
        service = object.__new__(WebService)
        service.plugin = SimpleNamespace(state=state)
        return service

    def _access(self, player="p1", origin="origin", scope="scope"):
        return WebAccess(scope=scope, origin=origin, player_id=player, player_name="玩家", expires=9999999999)

    def test_history_for_merges_same_conversation_only_and_is_newest_first(self):
        state = PlayState()
        state.targets["origin"] = Target(game_history={"p1": [
            {"game": "number", "mode": "solo", "result": "win", "time": 50, "outcome": "user_won"},
            {"game": "number", "mode": "solo", "result": "loss", "time": 10, "outcome": "bot_won"},
        ], "p2": [{"game": "number", "mode": "solo", "result": "win", "time": 99}]})
        state.targets["other:group"] = Target(game_history={"p1": [
            {"game": "gomoku", "mode": "solo", "result": "win", "time": 70, "outcome": "user_won"},
        ]})
        service = self._service(state)
        rows = service.history_for(self._access("p1"))
        self.assertEqual([row["time"] for row in rows], [50, 10])
        self.assertEqual([row["game"] for row in rows], ["number", "number"])
        self.assertEqual(service.history_for(self._access("p2"))[0]["time"], 99)
        self.assertEqual(service.history_for(self._access("")), [])
        # A different conversation scope sees nothing, even for the same player.
        self.assertEqual(service.history_for(self._access("p1", origin="another", scope="elsewhere")), [])

    def test_clear_records_clears_own_history_too_but_not_others_or_other_conversations(self):
        state = PlayState()
        state.finish(make_room(mode="pvp", seats=seats(2), outcome="user_won", uid="r1"), "赢", 100, GAMES)
        state.finish(make_room(mode="pvp", seats=seats(2), outcome="bot_won", uid="r2"), "输", 101, GAMES)
        target = state.targets["origin"]
        target.game_history["other_conv"] = [{"game": "number", "mode": "solo", "result": "win", "time": 1}]
        service = self._service(state)
        self.assertTrue(service.clear_records(self._access("p1")))
        self.assertNotIn("p1", target.game_records)
        self.assertNotIn("p1", target.game_history)
        self.assertIn("p2", target.game_records)
        self.assertEqual(len(service.history_for(self._access("p2"))), 2)
        self.assertIn("other_conv", target.game_history)
        # The second call is harmless and reports no more removals for p1.
        self.assertFalse(service.clear_records(self._access("p1")))


if __name__ == "__main__":
    unittest.main()
