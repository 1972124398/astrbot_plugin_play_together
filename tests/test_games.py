import copy
import json
import random
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_play_together.divination import cast_result, hexagram
from astrbot_plugin_play_together.games import GAMES, choose_game, game_key
from astrbot_plugin_play_together.idioms import WORDS
from astrbot_plugin_play_together.state import RECORD_OUTCOMES, PlayState, Room, Store, Target


class _ViewGame:
    """Minimal game handler that publishes a fixed view for finish() tests."""

    name = "测试玩法"
    web_script = ""

    def __init__(self, view):
        self.view = view

    def public(self, data, viewer="human"):
        return copy.deepcopy(self.view)

    def controls(self, data):
        return {}


class _BrokenGame(_ViewGame):
    """Game handler whose public view blows up, like a damaged old room."""

    def public(self, data, viewer="human"):
        raise ValueError("corrupt view")


class GameTests(unittest.TestCase):
    def test_number_guesses_and_hint_are_consistent(self):
        game = GAMES["number"]
        data = game.start({}, random.Random(1))
        data["answer"] = 17
        first = game.advance(data, "我猜12", random)
        self.assertIn("比 12 大", first.facts)
        self.assertEqual(data["low"], 13)
        self.assertEqual(data["left"], 5)
        self.assertIn("奇数", game.hint(data).facts)
        self.assertEqual(data["left"], 5)
        game.advance(data, "9", random)
        self.assertEqual(data["left"], 5)
        end = game.advance(data, "17", random)
        self.assertTrue(end.finished)
        self.assertEqual(end.outcome, "user_won")

    def test_number_losing_reveals_the_actual_answer(self):
        data = GAMES["number"].start({"number_attempts": 3}, random.Random(1))
        data["answer"] = 30
        for guess in (1, 2, 3):
            end = GAMES["number"].advance(data, str(guess), random)
        self.assertTrue(end.finished)
        self.assertIn("30", end.facts)

    def test_six_manual_casts_build_from_bottom_to_top_and_flip_old_lines(self):
        game = GAMES["coin_cast"]
        data = game.start({}, random)
        for invalid in ("[3, 3]", "[true, 2, 3]", "[3.0, 2, 3]", '"cast"', "blah"):
            self.assertFalse(game.advance(data, invalid, random).finished)
            self.assertEqual(data["casts"], [])
        for coins in ("[3,2,2]", "[3,3,3]", "[3,3,2]", "[3,2,2]", "[2,2,2]", "[3,3,2]"):
            turn = game.advance(data, coins, random)
            self.assertEqual(turn.finished, len(data["casts"]) == 6)
        self.assertEqual(turn.outcome, "divination_finished")
        view = game.public(data)
        self.assertEqual([line["value"] for line in view["lines"]], [7, 9, 8, 7, 6, 8])
        self.assertEqual(view["primary"]["number"], 54)
        self.assertEqual(view["changed"]["number"], 17)
        self.assertEqual(view["moving"], [2, 5])
        self.assertEqual(cast_result([[3, 2, 2]] * 6)["primary"]["name"], "乾")
        self.assertIsNone(cast_result([[3, 3, 2]] * 6)["changed"])

    def test_all_hexagrams_are_distinct(self):
        indices = {hexagram([(pattern >> index) & 1 for index in range(6)])["number"]
                   for pattern in range(64)}
        self.assertEqual(indices, set(range(1, 65)))
        self.assertEqual(hexagram([1, 0, 0, 0, 1, 0])["number"], 3)
        self.assertEqual(hexagram([0, 1, 0, 0, 0, 1])["number"], 4)

    def test_fortune_validates_topics_and_finishes_once(self):
        game = GAMES["fortune"]
        rng = random.Random(2)
        data = game.start({}, rng)
        self.assertFalse(game.advance(data, '{"topic":[]}', rng).finished)
        self.assertFalse(game.advance(data, '{"topic":"unknown"}', rng).finished)
        self.assertFalse(game.advance(data, '{"topic":"work","question":123}', rng).finished)
        self.assertEqual(data["picked"], [])
        self.assertNotIn("deck", game.public(data))
        turn = game.advance(data, '{"spread":"single","topic":"work","question":" 下周先做什么？ "}', rng)
        self.assertFalse(turn.finished)
        self.assertEqual(game.public(data)["cards"], [])
        self.assertFalse(game.advance(data, '{"slot":true}', rng).finished)
        turn = game.advance(data, '{"slot":0}', rng)
        view = game.public(data)
        self.assertTrue(turn.finished)
        self.assertEqual(view["topic"], "事业与合作")
        self.assertEqual(view["question"], "下周先做什么？")
        self.assertEqual(len(view["cards"]), 1)
        self.assertTrue(view["cards"][0]["interpretation"])
        game.advance(data, '{"topic":"general"}', rng)
        self.assertEqual(game.public(data), view)

    def test_story_leaves_room_for_the_next_sentence_and_finishes(self):
        game = GAMES["story"]
        data = game.start({"story_rounds": 2}, random.Random(2))
        self.assertFalse(game.accepts("今天的天气怎么样"))
        self.assertTrue(game.accepts("接：猫把钥匙吞了"))
        first = game.advance(data, "接：猫把钥匙吞了", random)
        self.assertTrue(first.story)
        self.assertFalse(first.finished)
        last = game.advance(data, "续：钥匙忽然唱起歌", random)
        self.assertTrue(last.finished)
        self.assertEqual(data["lines"][-1], "钥匙忽然唱起歌")

    def test_registered_games_and_aliases_allow_rotation(self):
        self.assertIsNone(game_key("猜拳"))
        self.assertEqual(game_key("三钱法"), "coin_cast")
        self.assertEqual(game_key("问卦"), "coin_cast")
        self.assertEqual(game_key("算命占卜"), "fortune")
        self.assertEqual(game_key("故事接龙"), "story")
        self.assertEqual(game_key("2048"), "merge_2048")
        self.assertEqual(game_key("翻翻乐"), "memory_match")
        self.assertEqual(game_key("扫雷"), "minesweeper")
        self.assertEqual(game_key("四连棋"), "connect_four")
        self.assertEqual(game_key("推箱子"), "sokoban")
        self.assertEqual(game_key("黑白棋"), "reversi")
        self.assertEqual(game_key("数字华容道"), "slide_puzzle")
        self.assertEqual(game_key("24点"), "twentyfour")
        self.assertEqual(game_key("数独"), "sudoku")
        self.assertEqual(game_key("连连看"), "link_match")
        self.assertEqual(game_key("斗兽棋"), "jungle_chess")
        self.assertEqual(game_key("blackjack"), "blackjack")
        self.assertEqual(game_key("hanoi"), "hanoi")
        self.assertEqual(game_key("数字炸弹"), "number_bomb")
        self.assertEqual(game_key("记忆对决"), "memory_duel")
        self.assertEqual(game_key("数织"), "nonogram")
        self.assertEqual(game_key("西洋跳棋"), "checkers")
        self.assertEqual(game_key("终极井字棋"), "ultimate_ttt")
        self.assertEqual(game_key("uttt"), "ultimate_ttt")
        self.assertEqual(game_key("九子棋"), "nine_morris")
        self.assertEqual(game_key("nine_morris"), "nine_morris")
        self.assertEqual(choose_game(["number", "fortune"], "number"), "fortune")

    def test_idiom_chain_enforces_exact_tail_membership_and_no_reuse(self):
        game = GAMES["idiom_chain"]
        data = {"chain": ["一心一意"], "rounds": 0}
        for word in ("", "心想事成", "意猫打鼓"):
            self.assertFalse(game.advance(data, word, random).finished)
        self.assertEqual(data, {"chain": ["一心一意"], "rounds": 0})
        game.advance(data, "「意气风发」", random.Random(2))
        self.assertEqual(data["chain"][1], "意气风发")
        self.assertEqual(data["chain"][2][0], "发")
        data = {"chain": ["心口如一", "一心一意", "意气风发", "发扬光大", "大快人心"], "rounds": 2}
        self.assertIn("已经接过", game.advance(data, "心口如一", random).facts)
        self.assertEqual(data["rounds"], 2)
        self.assertTrue(all(len(word) == 4 for word in WORDS))

    def test_picture_hints_guesses_and_reveal(self):
        game = GAMES["idiom_picture"]
        data = {"answer": "画蛇添足", "left": 5, "hints": 0, "revealed": False, "guesses": []}
        self.assertNotIn("answer", game.public(data))
        self.assertNotIn("画蛇添足", game.illustration_prompt(data))
        game.advance(data, "蛇", random)
        game.advance(data, "井底之蛙", random)
        game.advance(data, "井底之蛙", random)
        self.assertEqual(data["left"], 4)
        game.hint(data)
        self.assertIn("hint", game.public(data))
        self.assertNotIn("first", game.public(data))
        game.hint(data)
        self.assertEqual(game.public(data)["first"], "画")
        self.assertEqual(game.advance(data, "画蛇添足。", random).outcome, "user_won")
        self.assertEqual(game.public(data)["answer"], "画蛇添足")

    def test_ignored_invitation_is_silently_retired_until_return(self):
        state = PlayState()
        room = Room("scope", "origin", "number", "invite", 100, 200)
        state.rooms["scope"] = room
        self.assertEqual(state.expire(201), ["scope"])
        self.assertTrue(state.targets["origin"].ignored)
        state.touch(300, 100, "origin")
        self.assertFalse(state.targets["origin"].ignored)

    def test_game_state_can_resume_without_exposing_secret_as_status(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            state = PlayState()
            room = Room("scope", "origin", "number", "playing", 100, 200, data={"answer": 17}, last_public="比12大")
            state.rooms["scope"] = room
            store.save(asdict(state))
            restored = store.load().rooms["scope"]
            self.assertEqual(restored.data["answer"], 17)
            self.assertNotIn("17", restored.last_public)

    def test_restored_game_never_displaces_another_active_room(self):
        state = PlayState()
        chess = Room("scope", "origin", "xiangqi", "paused", 100, 300)
        active = Room("scope", "origin", "number", "playing", 150, 300)
        state.retired_rooms[chess.uid] = chess
        state.rooms[active.scope] = active
        state.restore_available_rooms(GAMES, 200)
        self.assertIs(state.rooms[active.scope], active)
        self.assertIs(state.retired_rooms[chess.uid], chess)
        state.rooms.clear()
        state.restore_available_rooms(GAMES, 210)
        self.assertIs(state.rooms[chess.scope], chess)
        self.assertEqual(chess.phase, "paused")
        self.assertFalse(state.retired_rooms)

    def test_idle_room_pauses_then_expires_after_its_retention(self):
        state = PlayState()
        room = Room("scope", "origin", "number", "playing", 100, 200,
                    data={"answer": 17}, last_public="比12大", retention=1000)
        state.rooms["scope"] = room
        state.expire(201)
        self.assertEqual(room.phase, "paused")
        self.assertEqual(room.data["answer"], 17)
        self.assertEqual(room.expires, 1201)
        self.assertEqual(room.revision, 1)
        self.assertEqual(state.expire(1200), [])
        state.expire(1202)
        self.assertFalse(state.rooms)
        self.assertEqual(state.targets["origin"].last_room_id, room.uid)

    def test_bad_save_is_preserved_before_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            original = '{"rooms":'
            store.path.write_text(original, encoding="utf-8")
            with self.assertRaises(ValueError):
                store.load()
            backups = list(Path(folder).glob("play.invalid-*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), original)

    def test_finish_records_each_outcome_in_the_right_bucket(self):
        buckets = {
            "user_won": "wins", "puzzle_win": "wins", "chain_complete": "wins",
            "bot_won": "losses", "puzzle_over": "losses", "adventure_loss": "losses",
            "draw": "draws",
            "story_finished": "completed", "adventure_end": "completed", "web_finished": "completed",
            "divination_finished": "completed", "tarot_finished": "completed",
        }
        self.assertEqual(set(RECORD_OUTCOMES), set(buckets))
        for outcome, bucket in buckets.items():
            with self.subTest(outcome=outcome):
                state = PlayState()
                room = Room("scope", "origin", "number", "ending", 100, 200,
                            player_id="p1", outcome=outcome, data=GAMES["number"].start({}, random.Random(1)))
                state.finish(room, "结果", 150, GAMES)
                record = state.targets["origin"].game_records["p1"]["number"]
                expected = {key: int(key == bucket) for key in ("wins", "losses", "draws", "completed")}
                expected["played"] = 1
                self.assertEqual(record, expected)

    def test_finish_ignores_stopped_empty_and_unknown_outcomes(self):
        for outcome in ("stopped", "", "future_unknown", None):
            with self.subTest(outcome=outcome):
                state = PlayState()
                room = Room("scope", "origin", "number", "ending", 100, 200, player_id="p1", outcome=outcome)
                state.finish(room, "先收好", 150, GAMES)
                self.assertTrue(room.recorded)
                self.assertEqual(state.targets["origin"].game_records, {})
                room.outcome = "user_won"
                state.finish(room, "迟到的结果", 160, GAMES)  # already settled
                self.assertEqual(state.targets["origin"].game_records, {})

    def test_repeated_finish_counts_once(self):
        state = PlayState()
        room = Room("scope", "origin", "number", "ending", 100, 200, player_id="p1", outcome="user_won")
        state.finish(room, "赢", 100, GAMES)
        state.finish(room, "赢", 101, GAMES)
        self.assertEqual(state.targets["origin"].game_records["p1"]["number"],
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0})

    def test_records_are_isolated_by_player_and_game(self):
        state = PlayState()

        def finished(player, game, outcome):
            room = Room("scope-" + player + game, "origin", game, "ending", 100, 200,
                        player_id=player, outcome=outcome)
            state.finish(room, "结果", 100, GAMES)

        finished("p1", "number", "user_won")
        finished("p1", "number", "bot_won")
        finished("p2", "number", "draw")
        finished("p1", "story", "story_finished")
        finished("", "number", "user_won")  # an unclaimed invite never counts
        records = state.targets["origin"].game_records
        self.assertEqual(set(records), {"p1", "p2"})
        self.assertEqual(records["p1"]["number"],
                         {"played": 2, "wins": 1, "losses": 1, "draws": 0, "completed": 0})
        self.assertEqual(records["p1"]["story"],
                         {"played": 1, "wins": 0, "losses": 0, "draws": 0, "completed": 1})
        self.assertEqual(records["p2"]["number"],
                         {"played": 1, "wins": 0, "losses": 0, "draws": 1, "completed": 0})
        self.assertNotIn("story", records["p2"])

    def test_paused_invite_and_recovered_ending_rooms_never_double_count(self):
        state = PlayState()
        paused = Room("paused", "origin", "number", "paused", 100, 200, player_id="p1")
        invite = Room("invite", "origin", "number", "invite", 100, 200)
        state.rooms = {"paused": paused, "invite": invite}
        state.expire(201)
        self.assertEqual(state.targets["origin"].game_records, {})
        self.assertTrue(state.targets["origin"].ignored)
        # A recovered "ending" room is counted when an older save never got to finish().
        ending = Room("ending", "origin", "number", "ending", 100, 200, player_id="p1", outcome="user_won")
        state.rooms["ending"] = ending
        state.expire(201)
        state.finish(ending, "收好", 202, GAMES)
        self.assertEqual(state.targets["origin"].game_records["p1"]["number"]["played"], 1)

    def test_records_round_trip_and_legacy_saves_load_empty(self):
        state = PlayState()
        room = Room("scope", "origin", "number", "ending", 100, 200, player_id="p1", outcome="user_won")
        state.rooms["scope"] = room
        state.finish(room, "赢", 150, GAMES)
        payload = json.loads(json.dumps(asdict(state), ensure_ascii=False))
        self.assertIn("game_records", payload["targets"]["origin"])
        self.assertTrue(payload["rooms"]["scope"]["recorded"])
        restored = PlayState.from_dict(payload)
        self.assertEqual(restored.targets["origin"].game_records["p1"]["number"],
                         {"played": 1, "wins": 1, "losses": 0, "draws": 0, "completed": 0})
        restored.finish(restored.rooms["scope"], "重试", 160, GAMES)  # crash retry after reload
        self.assertEqual(restored.targets["origin"].game_records["p1"]["number"]["played"], 1)
        legacy = PlayState.from_dict({
            "targets": {"origin": {"last_game": "number"}},
            "rooms": {"scope": {"scope": "scope", "origin": "origin", "game": "number",
                                "phase": "paused", "updated": 1, "expires": 2, "player_id": "p1"}},
        })
        self.assertEqual(legacy.targets["origin"].game_records, {})
        self.assertFalse(legacy.rooms["scope"].recorded)
        legacy.rooms["scope"].phase = "ending"
        legacy.rooms["scope"].outcome = "draw"
        legacy.finish(legacy.rooms["scope"], "和棋", 3, GAMES)
        self.assertEqual(legacy.targets["origin"].game_records["p1"]["number"],
                         {"played": 1, "wins": 0, "losses": 0, "draws": 1, "completed": 0})

    def test_corrupt_record_counters_are_repaired_instead_of_breaking_finish(self):
        target = Target(game_records={"p1": {"number": {"wins": "x", "losses": -2, "draws": True,
                                                        "completed": 1, "played": 99}}})
        state = PlayState(targets={"origin": target})
        room = Room("scope", "origin", "number", "ending", 100, 200, player_id="p1", outcome="user_won")
        state.finish(room, "赢", 100, GAMES)
        self.assertEqual(target.game_records["p1"]["number"],
                         {"played": 2, "wins": 1, "losses": 0, "draws": 0, "completed": 1})
        target.game_records = None
        room = Room("scope2", "origin", "number", "ending", 100, 200, player_id="p1", outcome="user_won")
        state.finish(room, "赢", 100, GAMES)
        self.assertEqual(target.game_records["p1"]["number"]["wins"], 1)


class GameBestsTests(unittest.TestCase):
    def test_finish_persists_only_whitelisted_json_safe_best_fields(self):
        view = {
            "game_name": "测试玩法",
            "difficulty": "expert",
            "best_score": 512,
            "best_moves": 30,
            "best_attempts": 2,
            "best_time": 45,
            "best_times": {"easy": 12, "expert": 45},
            "best_moves_by_difficulty": {"easy": 18, "expert": 30},
            "difficulties": [{"id": "expert", "best_time": 45, "best_moves": 30}],
            # Private or transient fields a view must never leak into the save.
            "board": [[2, 4], [8, 16]],
            "answer": "secret",
            "cards": [1, 2, 3, 4],
            "status": "won",
            "attempts": 2,
            "score": 512,
        }
        registry = {"view_game": _ViewGame(view)}
        state = PlayState()
        room = Room("scope", "origin", "view_game", "ending", 100, 200,
                    player_id="p1", outcome="puzzle_win", data={"state": "done"})
        state.finish(room, "赢", 150, registry)
        target = state.targets["origin"]
        expected = {key: view[key] for key in (
            "difficulty", "best_score", "best_moves", "best_attempts", "best_time",
            "best_times", "best_moves_by_difficulty", "difficulties")}
        self.assertEqual(target.game_bests, {"p1": {"view_game": expected}})
        self.assertEqual(set(target.game_bests["p1"]["view_game"]), set(expected))
        json.dumps(target.game_bests, allow_nan=False)  # must stay saveable

        # The saved bests and the finished snapshot are independent copies.
        target.game_bests["p1"]["view_game"]["best_times"]["easy"] = 999
        target.game_bests["p1"]["view_game"]["difficulties"][0]["best_time"] = 999
        self.assertEqual(target.last_room["view"]["best_times"]["easy"], 12)
        self.assertEqual(target.last_room["view"]["difficulties"][0]["best_time"], 45)
        # Nor can mutating the source view reach the saved bests.
        view["best_times"]["expert"] = 1
        view["difficulties"][0]["best_time"] = 1
        self.assertEqual(target.game_bests["p1"]["view_game"]["best_times"]["expert"], 45)
        self.assertEqual(target.game_bests["p1"]["view_game"]["best_times"]["easy"], 999)
        self.assertEqual(target.game_bests["p1"]["view_game"]["difficulties"][0]["best_time"], 999)
        self.assertEqual(target.last_room["view"]["best_times"]["expert"], 45)
        self.assertEqual(target.last_room["view"]["difficulties"][0]["best_time"], 45)

    def test_finish_of_a_real_game_saves_the_record_restart_reads(self):
        from astrbot_plugin_play_together.twentyfour import solve_24

        game = GAMES["twentyfour"]
        data = game.start({}, random.Random(9))
        solution = solve_24(data["cards"], limit=1)[0]
        turn = game.advance(data, solution, random.Random(1))
        self.assertTrue(turn.finished)
        self.assertEqual(turn.outcome, "puzzle_win")
        self.assertEqual(data["best_attempts"], 0)
        state = PlayState()
        room = Room("scope", "origin", "twentyfour", "ending", 100, 200,
                    player_id="p1", outcome="puzzle_win", data=data)
        state.finish(room, turn.facts, 150, GAMES)
        target = state.targets["origin"]
        bests = target.game_bests["p1"]["twentyfour"]
        self.assertEqual(bests, {"best_attempts": 0})
        # The saved field is exactly what a fresh restart consumes.
        fresh = game.restart({}, random.Random(10), bests)
        self.assertEqual(fresh["best_attempts"], 0)
        self.assertEqual(fresh["attempts"], 0)

    def test_record_bests_sanitizes_unsafe_values_and_repairs_corrupt_shapes(self):
        state = PlayState()
        target = Target()
        room = Room("scope", "origin", "minesweeper", "ending", 100, 200,
                    player_id="p1", outcome="stopped", data={"x": 1})
        unsafe = object()
        view = {
            "difficulty": unsafe,               # arbitrary object: dropped
            "best_score": float("inf"),         # non-finite float: dropped
            "best_moves": {1, 2},               # set: dropped
            "best_attempts": True,              # booleans stay booleans
            "best_time": 3.5,                   # finite floats stay
            "best_times": {"easy": 12, "bad": float("nan"), 7: 3, "obj": unsafe},
            "best_moves_by_difficulty": [12, unsafe, 30],
            "difficulties": [{"id": "easy", "best_time": 12, "junk": unsafe}, object()],
            "board": [[1, 2]],                  # not whitelisted
        }
        self.assertTrue(state.record_bests(target, room, view))
        saved = target.game_bests["p1"]["minesweeper"]
        self.assertEqual(set(saved), {"best_attempts", "best_time", "best_times",
                                      "best_moves_by_difficulty", "difficulties"})
        self.assertIs(saved["best_attempts"], True)
        self.assertEqual(saved["best_time"], 3.5)
        self.assertEqual(saved["best_times"], {"easy": 12})
        self.assertEqual(saved["best_moves_by_difficulty"], [12, 30])
        self.assertEqual(saved["difficulties"], [{"id": "easy", "best_time": 12}])
        json.dumps(saved, allow_nan=False)

        # A cyclic view must not recurse forever or smuggle itself into the save.
        cyclic = {"difficulty": "easy"}
        cyclic["best_times"] = cyclic
        self.assertTrue(state.record_bests(target, room, cyclic))
        saved = target.game_bests["p1"]["minesweeper"]
        self.assertEqual(saved["difficulty"], "easy")
        self.assertEqual(saved["best_times"], {"difficulty": "easy"})
        json.dumps(target.game_bests, allow_nan=False)

        # Hand-edited saves can corrupt the bests mapping itself; repair and
        # keep going instead of raising or dropping the valid new record.
        target.game_bests = []
        self.assertTrue(state.record_bests(target, room, {"difficulty": "expert"}))
        self.assertEqual(target.game_bests, {"p1": {"minesweeper": {"difficulty": "expert"}}})
        target.game_bests = {"p1": []}
        self.assertTrue(state.record_bests(target, room, {"best_times": {"easy": 7}}))
        self.assertEqual(target.game_bests, {"p1": {"minesweeper": {"best_times": {"easy": 7}}}})
        target.game_bests = {"p1": {"minesweeper": "broken"}}
        self.assertTrue(state.record_bests(target, room, {"best_moves": 9}))
        self.assertEqual(target.game_bests, {"p1": {"minesweeper": {"best_moves": 9}}})

        # Existing saved fields survive a later partial view (merge, not replace).
        target.game_bests = {"p1": {"minesweeper": {"difficulty": "expert", "best_times": {"easy": 7}}}}
        self.assertTrue(state.record_bests(target, room, {"best_time": 11}))
        self.assertEqual(target.game_bests["p1"]["minesweeper"],
                         {"difficulty": "expert", "best_times": {"easy": 7}, "best_time": 11})

        # Bad view containers and non-string identifiers are ignored safely.
        for bad_view in (None, [], "text", 24):
            self.assertFalse(state.record_bests(target, room, bad_view))
        bad_room = Room("scope2", "origin", "minesweeper", "ending", 100, 200,
                        player_id=["p1"], data={"x": 1})
        self.assertFalse(state.record_bests(target, bad_room, {"difficulty": "easy"}))
        bad_room.player_id = "p1"
        bad_room.game = []
        self.assertFalse(state.record_bests(target, bad_room, {"difficulty": "easy"}))
        self.assertEqual(target.game_bests["p1"]["minesweeper"]["difficulty"], "expert")

    def test_finish_tolerates_a_broken_view_and_a_removed_game(self):
        state = PlayState()
        room = Room("scope", "origin", "removed_game", "ending", 100, 200,
                    player_id="p1", outcome="user_won", data={"x": 1})
        state.finish(room, "赢", 150, GAMES)
        target = state.targets["origin"]
        self.assertEqual(target.last_room["view"], {})
        self.assertEqual(target.game_bests, {})

        state = PlayState()
        room = Room("scope", "origin", "view_game", "ending", 100, 200,
                    player_id="p1", outcome="user_won", data={"state": "x"})
        state.finish(room, "赢", 150, {"view_game": _BrokenGame({})})
        target = state.targets["origin"]
        self.assertEqual(target.last_room["view"], {})
        self.assertEqual(target.game_bests, {})

        registry = {"view_game": _ViewGame({"best_attempts": object(), "difficulty": "classic",
                                            "board": [[1]]})}
        state = PlayState()
        room = Room("scope", "origin", "view_game", "ending", 100, 200,
                    player_id="p1", outcome="stopped", data={"state": "x"})
        state.finish(room, "收好", 150, registry)
        expected = {"p1": {"view_game": {"difficulty": "classic"}}}
        self.assertEqual(state.targets["origin"].game_bests, expected)
        # A crash-retry of the same finish is harmless and never loses bests.
        state.finish(room, "重试", 160, registry)
        self.assertEqual(state.targets["origin"].game_bests, expected)

    def test_game_bests_round_trip_and_legacy_targets_default_to_empty(self):
        state = PlayState()
        room = Room("scope", "origin", "number", "ending", 100, 200, player_id="p1", outcome="user_won")
        state.finish(room, "赢", 150, GAMES)
        target = state.targets["origin"]
        target.game_bests = {"p1": {"twentyfour": {"best_attempts": 0, "best_times": {"classic": 12}}}}
        payload = json.loads(json.dumps(asdict(state), ensure_ascii=False))
        self.assertEqual(payload["targets"]["origin"]["game_bests"], target.game_bests)
        restored = PlayState.from_dict(payload)
        self.assertEqual(restored.targets["origin"].game_bests, target.game_bests)
        self.assertEqual(restored.targets["origin"].game_records["p1"]["number"]["wins"], 1)

        # Saves written before game_bests existed load with an empty mapping
        # (no migration needed) and serialize it again on the next save.
        legacy = PlayState.from_dict({
            "targets": {"origin": {"last_game": "number", "last_room": {}}},
            "rooms": {"scope": {"scope": "scope", "origin": "origin", "game": "number",
                                "phase": "paused", "updated": 1, "expires": 2, "player_id": "p1"}},
        })
        self.assertEqual(legacy.targets["origin"].game_bests, {})
        self.assertIn("game_bests", asdict(legacy.targets["origin"]))
        self.assertIn("game_records", asdict(legacy.targets["origin"]))

    def test_finish_settles_corrupt_outcome_without_counting_or_crashing(self):
        for outcome in ([], {}, ["user_won"], {"outcome": "user_won"}):
            with self.subTest(outcome=outcome):
                state = PlayState()
                room = Room("scope", "origin", "number", "ending", 100, 200,
                            player_id="p1", outcome=outcome)
                state.finish(room, "结果", 150, GAMES)
                self.assertTrue(room.recorded)
                self.assertEqual(state.targets["origin"].game_records, {})
                # A later repaired outcome on an already-settled room never counts.
                room.outcome = "user_won"
                state.finish(room, "迟到的结果", 160, GAMES)
                self.assertEqual(state.targets["origin"].game_records, {})

    def test_finish_ignores_non_string_player_and_game_without_crashing(self):
        for player in ([], {}, ["p1"], {"id": "p1"}, 42, None):
            with self.subTest(player=player):
                state = PlayState()
                room = Room("scope", "origin", "number", "ending", 100, 200,
                            player_id=player, outcome="user_won")
                state.finish(room, "结果", 150, GAMES)
                self.assertEqual(state.targets["origin"].game_records, {})
                self.assertEqual(state.targets["origin"].game_bests, {})
        for game in ([], {}, ["number"], 7, None):
            with self.subTest(game=game):
                state = PlayState()
                room = Room("scope", "origin", game, "ending", 100, 200,
                            player_id="p1", outcome="user_won")
                state.finish(room, "结果", 150, GAMES)
                self.assertTrue(room.recorded)
                self.assertEqual(state.targets["origin"].game_records, {})
                self.assertEqual(state.targets["origin"].game_bests, {})
